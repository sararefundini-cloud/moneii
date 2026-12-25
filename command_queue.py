"""
Command queue / single authority for Moneii mutations.

All state-changing operations must go through `submit()`.

Responsibilities:
1. Parse & validate the incoming command envelope
2. Check idempotency (operation_id already applied?)
3. Check basic RBAC (role → allowed ops)
4. Buffer dependent mutations if a referenced person/employment does not yet exist
5. Apply the mutation via mutations.apply_mutation
6. Write structured audit event(s)
7. Flush any previously buffered commands that are now unblocked

This keeps the fast path (validate → apply → audit) clean and deterministic.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Optional

import audit_log
import mutations
from schema import (
    MutationCommand,
    MutationOp,
    command_from_dict,
    new_id,
    to_dict,
)


# ---------------------------------------------------------------------------
# Pending (dependency) buffer table
# ---------------------------------------------------------------------------

PENDING_DDL = """
CREATE TABLE IF NOT EXISTS pending_commands (
    operation_id    TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'demo-co',
    op              TEXT NOT NULL,
    actor_id        TEXT NOT NULL,
    actor_role      TEXT NOT NULL,
    payload_json    TEXT NOT NULL,
    effective_from  TEXT,
    created_at      TEXT NOT NULL,
    depends_on      TEXT,          -- person_id or employment_id that must exist
    reason          TEXT
);
"""


def setup(db: sqlite3.Connection) -> None:
    """Ensure mutation tables + audit + pending buffer exist."""
    mutations.setup(db)
    audit_log.setup(db)
    db.executescript(PENDING_DDL)
    pending_columns = {
        row[1] for row in db.execute("PRAGMA table_info(pending_commands)")
    }
    if "actor_role" not in pending_columns:
        db.execute(
            "ALTER TABLE pending_commands "
            "ADD COLUMN actor_role TEXT NOT NULL DEFAULT 'hr_staff'"
        )
    if "tenant_id" not in pending_columns:
        db.execute(
            "ALTER TABLE pending_commands "
            "ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'demo-co'"
        )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_pending_tenant_dependency "
        "ON pending_commands(tenant_id, depends_on)"
    )


# ---------------------------------------------------------------------------
# Simple RBAC map (extends the existing role model)
# ---------------------------------------------------------------------------

# Roles that may perform each operation
ALLOWED_ROLES: dict[MutationOp, set[str]] = {
    MutationOp.HIRE_EMPLOYEE: {"hr_staff", "admin"},
    MutationOp.TERMINATE_EMPLOYEE: {"hr_staff", "admin"},
    MutationOp.REHIRE_EMPLOYEE: {"hr_staff", "admin"},
    MutationOp.TRANSFER_POSITION: {"hr_staff", "admin"},
    MutationOp.UPDATE_COMPENSATION: {"hr_staff", "admin"},
    MutationOp.UPDATE_WORK_LOCATION: {"hr_staff", "admin"},
    MutationOp.ENROLL_BENEFIT: {"hr_staff", "admin"},
    MutationOp.CHANGE_BENEFIT: {"hr_staff", "admin"},
    MutationOp.RECORD_TIME: {"hr_staff", "admin"},
    MutationOp.SET_REPORTS_TO: {"hr_staff", "admin"},
    MutationOp.CREATE_POSITION: {"admin"},
    MutationOp.CREATE_ORG_UNIT: {"admin"},
}


def _check_rbac(cmd: MutationCommand, role: str) -> None:
    allowed = ALLOWED_ROLES.get(cmd.op, set())
    if role not in allowed and role != "admin":
        raise PermissionError(
            f"Role '{role}' is not allowed to perform '{cmd.op.value}'"
        )


# ---------------------------------------------------------------------------
# Dependency helpers
# ---------------------------------------------------------------------------

def _person_exists(
    db: sqlite3.Connection, tenant_id: str, person_id: str
) -> bool:
    row = db.execute(
        "SELECT 1 FROM persons WHERE tenant_id = ? AND person_id = ? LIMIT 1",
        (tenant_id, person_id),
    ).fetchone()
    return row is not None


def _resolve_dependency(cmd: MutationCommand) -> Optional[str]:
    """
    Return a person_id that must already exist, or None if no dependency.
    """
    p = cmd.payload
    if cmd.op in (
        MutationOp.TERMINATE_EMPLOYEE,
        MutationOp.SCHEDULE_LEAVE,
        MutationOp.UPDATE_COMPENSATION,
        MutationOp.UPDATE_WORK_LOCATION,
        MutationOp.TRANSFER_POSITION,
        MutationOp.ENROLL_BENEFIT,
        MutationOp.SET_REPORTS_TO,
    ):
        return p.get("person_id")
    return None


# ---------------------------------------------------------------------------
# Core submit path
# ---------------------------------------------------------------------------

def submit(
    db: sqlite3.Connection,
    raw: dict,
    *,
    role: str = "hr_staff",
) -> dict:
    """
    Single entry point for every mutation.

    Returns a result dict:
    {
        "status": "applied" | "pending" | "duplicate" | "rejected",
        "operation_id": "...",
        "result": {...}          # only when applied
        "events": [...]          # audit events written
        "error": "..."           # only when rejected
    }
    """
    try:
        cmd = command_from_dict(raw)
    except ValueError as e:
        return {
            "status": "rejected",
            "operation_id": raw.get("operation_id"),
            "error": str(e),
        }

    # 1. Fast-path idempotency check (optimistic)
    if audit_log.already_applied(db, cmd.tenant_id, cmd.operation_id):
        existing = audit_log.get_by_operation(
            db, cmd.tenant_id, cmd.operation_id
        )
        return {
            "status": "duplicate",
            "operation_id": cmd.operation_id,
            "events": existing,
            "detail": "operation_id already applied; no changes made",
        }

    # 2. RBAC
    try:
        _check_rbac(cmd, role)
    except PermissionError as e:
        return {
            "status": "rejected",
            "operation_id": cmd.operation_id,
            "error": str(e),
        }

    # 3. Dependency check → buffer if needed
    depends_on = _resolve_dependency(cmd)
    if depends_on and not _person_exists(db, cmd.tenant_id, depends_on):
        try:
            db.execute(
                """
                INSERT INTO pending_commands(
                    operation_id, tenant_id, op, actor_id, actor_role, payload_json,
                    effective_from, created_at, depends_on, reason
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    cmd.operation_id,
                    cmd.tenant_id,
                    cmd.op.value,
                    cmd.actor_id,
                    role,
                    json.dumps(cmd.payload),
                    cmd.effective_from,
                    cmd.created_at,
                    depends_on,
                    f"Waiting for person_id={depends_on}",
                ),
            )
        except sqlite3.IntegrityError:
            return {
                "status": "duplicate",
                "operation_id": cmd.operation_id,
                "detail": "operation_id already pending; no changes made",
            }
        return {
            "status": "pending",
            "operation_id": cmd.operation_id,
            "depends_on": depends_on,
            "detail": f"Buffered until person_id={depends_on} exists",
        }

    # 4. Claim operation_id (UNIQUE constraint) + apply + audit
    #    Must happen in the same transaction so a failed mutation
    #    rolls back the claim and concurrent requests cannot both succeed.
    db.execute("SAVEPOINT mutation_submit")
    try:
        audit_log.claim_operation(
            db,
            operation_id=cmd.operation_id,
            tenant_id=cmd.tenant_id,
            op=cmd.op.value,
            actor_id=cmd.actor_id,
        )
    except sqlite3.IntegrityError:
        # Race: another request claimed the same operation_id first
        db.execute("ROLLBACK TO mutation_submit")
        db.execute("RELEASE mutation_submit")
        existing = audit_log.get_by_operation(
            db, cmd.tenant_id, cmd.operation_id
        )
        return {
            "status": "duplicate",
            "operation_id": cmd.operation_id,
            "events": existing,
            "detail": "operation_id already applied (lost race); no changes made",
        }

    try:
        result = mutations.apply_mutation(db, cmd)
    except mutations.LeaveConflictError as e:
        db.execute("ROLLBACK TO mutation_submit")
        db.execute("RELEASE mutation_submit")
        return {
            "status": "rejected",
            "operation_id": cmd.operation_id,
            "error": e.conflict,
        }
    except ValueError as e:
        # Mutation failed after claim — caller’s transaction must roll back
        # so the operation_id is not left claimed without a successful change.
        db.execute("ROLLBACK TO mutation_submit")
        db.execute("RELEASE mutation_submit")
        raise

    entity_type = "person"
    entity_id = result.get("person_id") or result.get("employment_id") or "unknown"
    event = audit_log.append(
        db,
        command=cmd,
        entity_type=entity_type,
        entity_id=entity_id,
        after=result,
        detail=(
            f"{cmd.op.value} applied; leave conflict overridden: "
            f"{result['leave_conflict_override']['reason']}"
            if cmd.op == MutationOp.TERMINATE_EMPLOYEE
            and result.get("leave_conflict_override")
            else f"{cmd.op.value} applied"
        ),
        effective_date=cmd.effective_from,
    )

    # 5. Flush any pending commands unblocked by this hire
    flushed = []
    if cmd.op == MutationOp.HIRE_EMPLOYEE and result.get("person_id"):
        flushed = _flush_pending(db, cmd.tenant_id, result["person_id"])

    db.execute("RELEASE mutation_submit")
    return {
        "status": "applied",
        "operation_id": cmd.operation_id,
        "result": result,
        "events": [to_dict(event)],
        "flushed": flushed,
    }


def submit_canonical(
    db: sqlite3.Connection,
    raw: dict,
    *,
    actor_id: str,
    tenant_id: str,
    role: str,
) -> dict:
    """Submit a canonical command using identity and tenant from the session."""
    command = dict(raw)
    command["actor_id"] = actor_id
    command["tenant_id"] = tenant_id
    return submit(db, command, role=role)


def _flush_pending(
    db: sqlite3.Connection,
    tenant_id: str,
    person_id: str,
) -> list[dict]:
    """
    Re-submit any buffered commands that were waiting on this person_id.
    """
    rows = db.execute(
        "SELECT * FROM pending_commands WHERE tenant_id = ? AND depends_on = ?",
        (tenant_id, person_id),
    ).fetchall()

    results = []
    for row in rows:
        raw = {
            "operation_id": row["operation_id"],
            "tenant_id": row["tenant_id"],
            "op": row["op"],
            "actor_id": row["actor_id"],
            "payload": json.loads(row["payload_json"]),
            "effective_from": row["effective_from"],
        }
        # Remove from pending first so a failure does not loop forever
        db.execute(
            "DELETE FROM pending_commands WHERE tenant_id = ? AND operation_id = ?",
            (row["tenant_id"], row["operation_id"]),
        )
        outcome = submit(db, raw, role=row["actor_role"])
        results.append(outcome)

    return results


# ---------------------------------------------------------------------------
# Convenience read helpers
# ---------------------------------------------------------------------------

def list_pending(db: sqlite3.Connection, tenant_id: str) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM pending_commands WHERE tenant_id = ? ORDER BY created_at",
        (tenant_id,),
    ).fetchall()
    return [dict(r) for r in rows]
