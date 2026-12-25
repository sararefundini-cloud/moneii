"""
Append-only structured audit log for Moneii.

Every accepted mutation writes one AuditEvent.
The log is the source of truth for "what changed and when".

Hardening:
- operation_id is recorded in its own table with a UNIQUE constraint
  so concurrent requests cannot both pass the idempotency check.
- SQLite triggers block UPDATE and DELETE on audit_events
  (convention becomes enforcement inside the database).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Optional

from schema import AuditEvent, MutationCommand, new_id, to_dict, utc_now_iso


# ---------------------------------------------------------------------------
# Table setup + append-only protection
# ---------------------------------------------------------------------------

DDL = """
-- Dedicated uniqueness table for operation_id (idempotency key)
CREATE TABLE IF NOT EXISTS applied_operations (
    operation_id  TEXT PRIMARY KEY,          -- UNIQUE by primary key
    tenant_id     TEXT NOT NULL DEFAULT 'demo-co',
    applied_at    TEXT NOT NULL,
    op            TEXT NOT NULL,
    actor_id      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id        TEXT PRIMARY KEY,
    operation_id    TEXT NOT NULL,
    tenant_id       TEXT NOT NULL DEFAULT 'demo-co',
    op              TEXT NOT NULL,
    actor_id        TEXT NOT NULL,
    entity_type     TEXT NOT NULL,
    entity_id       TEXT NOT NULL,
    effective_date  TEXT,
    recorded_at     TEXT NOT NULL,
    schema_version  TEXT NOT NULL,
    before_json     TEXT,
    after_json      TEXT,
    detail          TEXT,
    FOREIGN KEY (operation_id) REFERENCES applied_operations(operation_id)
);

CREATE INDEX IF NOT EXISTS idx_audit_operation_id ON audit_events(operation_id);
CREATE INDEX IF NOT EXISTS idx_audit_entity       ON audit_events(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_audit_recorded_at  ON audit_events(recorded_at);
CREATE INDEX IF NOT EXISTS idx_audit_op           ON audit_events(op);

-- Enforce append-only: reject any UPDATE or DELETE on audit_events
CREATE TRIGGER IF NOT EXISTS audit_events_no_update
BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only: UPDATE forbidden');
END;

CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only: DELETE forbidden');
END;

-- Also protect the operation registry
CREATE TRIGGER IF NOT EXISTS applied_operations_no_update
BEFORE UPDATE ON applied_operations
BEGIN
    SELECT RAISE(ABORT, 'applied_operations is append-only: UPDATE forbidden');
END;

CREATE TRIGGER IF NOT EXISTS applied_operations_no_delete
BEFORE DELETE ON applied_operations
BEGIN
    SELECT RAISE(ABORT, 'applied_operations is append-only: DELETE forbidden');
END;
"""


def setup(db: sqlite3.Connection) -> None:
    """Create tables, indexes, and append-only triggers."""
    db.executescript(DDL)
    for table in ("applied_operations", "audit_events"):
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if "tenant_id" not in columns:
            db.execute(
                f"ALTER TABLE {table} "
                "ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'demo-co'"
            )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_tenant_operation "
        "ON audit_events(tenant_id, operation_id)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_tenant_recorded "
        "ON audit_events(tenant_id, recorded_at)"
    )


# ---------------------------------------------------------------------------
# Idempotency
# ---------------------------------------------------------------------------

def already_applied(
    db: sqlite3.Connection, tenant_id: str, operation_id: str
) -> bool:
    """
    True if this operation_id has already been recorded.
    Uses the UNIQUE primary key table so the check is race-safe
    when combined with the INSERT in the same transaction.
    """
    row = db.execute(
        "SELECT 1 FROM applied_operations WHERE tenant_id = ? AND operation_id = ? LIMIT 1",
        (tenant_id, operation_id),
    ).fetchone()
    return row is not None


def claim_operation(
    db: sqlite3.Connection,
    *,
    operation_id: str,
    tenant_id: str,
    op: str,
    actor_id: str,
) -> None:
    """
    Record the operation_id as applied.
    Must be called in the same transaction as the mutation + audit write.
    Raises sqlite3.IntegrityError if the operation_id already exists
    (this is the race-safe rejection path).
    """
    db.execute(
        """
        INSERT INTO applied_operations (operation_id, tenant_id, applied_at, op, actor_id)
        VALUES (?, ?, ?, ?, ?)
        """,
        (operation_id, tenant_id, utc_now_iso(), op, actor_id),
    )


# ---------------------------------------------------------------------------
# Write path (fast path)
# ---------------------------------------------------------------------------

def append(
    db: sqlite3.Connection,
    *,
    command: MutationCommand,
    entity_type: str,
    entity_id: str,
    before: Optional[dict] = None,
    after: Optional[dict] = None,
    detail: Optional[str] = None,
    effective_date: Optional[str] = None,
) -> AuditEvent:
    """
    Append one structured audit event.
    Caller is responsible for calling claim_operation() first
    in the same transaction.
    """
    event = AuditEvent(
        event_id=new_id("evt_"),
        operation_id=command.operation_id,
        tenant_id=command.tenant_id,
        op=command.op.value if hasattr(command.op, "value") else str(command.op),
        actor_id=command.actor_id,
        entity_type=entity_type,
        entity_id=entity_id,
        effective_date=effective_date or command.effective_from,
        recorded_at=utc_now_iso(),
        schema_version=command.schema_version,
        before=before,
        after=after,
        detail=detail,
    )

    db.execute(
        """
        INSERT INTO audit_events (
            event_id, operation_id, tenant_id, op, actor_id,
            entity_type, entity_id, effective_date, recorded_at,
            schema_version, before_json, after_json, detail
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event.event_id,
            event.operation_id,
            event.tenant_id,
            event.op,
            event.actor_id,
            event.entity_type,
            event.entity_id,
            event.effective_date,
            event.recorded_at,
            event.schema_version,
            json.dumps(to_dict(before)) if before is not None else None,
            json.dumps(to_dict(after)) if after is not None else None,
            detail,
        ),
    )
    return event


# ---------------------------------------------------------------------------
# Read helpers
# ---------------------------------------------------------------------------

def _row_to_event(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["before"] = json.loads(d.pop("before_json")) if d.get("before_json") else None
    d["after"] = json.loads(d.pop("after_json")) if d.get("after_json") else None
    return d


def list_events(
    db: sqlite3.Connection,
    *,
    tenant_id: str,
    limit: int = 200,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    operation_id: Optional[str] = None,
) -> list[dict]:
    """Return recent audit events, optionally filtered."""
    clauses = ["tenant_id = ?"]
    params: list[Any] = [tenant_id]

    if entity_type:
        clauses.append("entity_type = ?")
        params.append(entity_type)
    if entity_id:
        clauses.append("entity_id = ?")
        params.append(entity_id)
    if operation_id:
        clauses.append("operation_id = ?")
        params.append(operation_id)

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"""
        SELECT * FROM audit_events
        {where}
        ORDER BY recorded_at DESC, event_id DESC
        LIMIT ?
    """
    params.append(min(max(limit, 1), 2000))
    rows = db.execute(sql, params).fetchall()
    return [_row_to_event(r) for r in rows]


def get_by_operation(
    db: sqlite3.Connection, tenant_id: str, operation_id: str
) -> list[dict]:
    """All events produced by a single operation_id (normally 0 or 1)."""
    return list_events(
        db, tenant_id=tenant_id, operation_id=operation_id, limit=10
    )


def entity_history(
    db: sqlite3.Connection,
    tenant_id: str,
    entity_type: str,
    entity_id: str,
    limit: int = 100,
) -> list[dict]:
    """Full change history for one entity."""
    return list_events(
        db, tenant_id=tenant_id, entity_type=entity_type,
        entity_id=entity_id, limit=limit,
    )
