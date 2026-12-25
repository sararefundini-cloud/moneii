"""
Mutation protocol for Moneii.

Each function validates a specific operation, applies the state change
to the effective-dated tables, and returns the entities that were
created or modified so the caller can write audit events.

These functions do NOT talk to the command queue or the audit log.
They are pure "apply this validated change" helpers.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from typing import Any, Optional

import org_graph
from schema import (
    MutationCommand,
    MutationOp,
    PersonStatus,
    EmploymentType,
    PayType,
    new_id,
    to_dict,
)


# ---------------------------------------------------------------------------
# Table setup for the canonical model
# ---------------------------------------------------------------------------

CANONICAL_DDL = """
CREATE TABLE IF NOT EXISTS persons (
    person_id       TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'demo-co',
    legal_name      TEXT NOT NULL,
    preferred_name  TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS employments (
    employment_id     TEXT PRIMARY KEY,
    tenant_id         TEXT NOT NULL DEFAULT 'demo-co',
    person_id         TEXT NOT NULL REFERENCES persons(person_id),
    status            TEXT NOT NULL,
    employment_type   TEXT NOT NULL DEFAULT 'full_time',
    hire_date         TEXT,
    termination_date  TEXT,
    termination_reason_code TEXT,
    notes             TEXT,
    effective_from    TEXT NOT NULL,
    effective_to      TEXT,
    recorded_at       TEXT NOT NULL,
    recorded_by       TEXT
);

CREATE TABLE IF NOT EXISTS positions (
    position_id   TEXT PRIMARY KEY,
    tenant_id     TEXT NOT NULL DEFAULT 'demo-co',
    title         TEXT NOT NULL,
    job_code      TEXT,
    description   TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS org_units (
    org_unit_id         TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL DEFAULT 'demo-co',
    name                TEXT NOT NULL,
    parent_org_unit_id  TEXT,
    cost_center_code    TEXT,
    created_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS placements (
    placement_id          TEXT PRIMARY KEY,
    tenant_id             TEXT NOT NULL DEFAULT 'demo-co',
    employment_id         TEXT NOT NULL,
    person_id             TEXT NOT NULL,
    position_id           TEXT NOT NULL,
    org_unit_id           TEXT,
    reports_to_person_id  TEXT,
    effective_from        TEXT NOT NULL,
    effective_to          TEXT,
    recorded_at           TEXT NOT NULL,
    recorded_by           TEXT
);

CREATE TABLE IF NOT EXISTS compensations (
    compensation_id  TEXT PRIMARY KEY,
    tenant_id        TEXT NOT NULL DEFAULT 'demo-co',
    employment_id    TEXT NOT NULL,
    person_id        TEXT NOT NULL,
    pay_type         TEXT NOT NULL,
    rate             TEXT NOT NULL,
    currency         TEXT NOT NULL DEFAULT 'USD',
    frequency        TEXT NOT NULL DEFAULT 'hourly',
    effective_from   TEXT NOT NULL,
    effective_to     TEXT,
    recorded_at      TEXT NOT NULL,
    recorded_by      TEXT
);

CREATE TABLE IF NOT EXISTS work_locations_v2 (
    location_id     TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'demo-co',
    employment_id   TEXT NOT NULL,
    person_id       TEXT NOT NULL,
    state           TEXT NOT NULL,
    country         TEXT NOT NULL DEFAULT 'US',
    city            TEXT,
    effective_from  TEXT NOT NULL,
    effective_to    TEXT,
    recorded_at     TEXT NOT NULL,
    recorded_by     TEXT
);

CREATE TABLE IF NOT EXISTS benefit_enrollments (
    enrollment_id   TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'demo-co',
    employment_id   TEXT NOT NULL,
    person_id       TEXT NOT NULL,
    plan_code       TEXT NOT NULL,
    coverage_level  TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active',
    effective_from  TEXT NOT NULL,
    effective_to    TEXT,
    recorded_at     TEXT NOT NULL,
    recorded_by     TEXT
);

CREATE TABLE IF NOT EXISTS scheduled_leaves (
    leave_id        TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'demo-co',
    person_id       TEXT NOT NULL,
    employment_id   TEXT,
    leave_type      TEXT NOT NULL,
    start_date      TEXT NOT NULL,
    end_date        TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'scheduled',
    recorded_at     TEXT NOT NULL,
    recorded_by     TEXT
);

CREATE INDEX IF NOT EXISTS idx_emp_person ON employments(person_id);
CREATE INDEX IF NOT EXISTS idx_place_person ON placements(person_id);
CREATE INDEX IF NOT EXISTS idx_comp_person ON compensations(person_id);
CREATE INDEX IF NOT EXISTS idx_loc_person ON work_locations_v2(person_id);
"""

JD_REVIEW_DDL = """
CREATE TABLE IF NOT EXISTS jd_reviews (
    review_id          INTEGER PRIMARY KEY,
    tenant_id          TEXT NOT NULL,
    jd_id              TEXT NOT NULL,
    job_id             TEXT,
    role               TEXT,
    jd_version         INTEGER NOT NULL,
    job_level          TEXT,
    status             TEXT NOT NULL,
    source_event       TEXT,
    last_reviewed_at   TEXT,
    reviewed_by        TEXT
);

CREATE INDEX IF NOT EXISTS idx_jd_reviews_lookup
    ON jd_reviews(tenant_id, jd_id, jd_version, last_reviewed_at);
CREATE INDEX IF NOT EXISTS idx_jd_reviews_job
    ON jd_reviews(tenant_id, job_id, jd_version, last_reviewed_at);

CREATE TABLE IF NOT EXISTS role_evolution_versions (
    evolution_id       INTEGER PRIMARY KEY,
    tenant_id          TEXT NOT NULL,
    role_key           TEXT NOT NULL,
    role               TEXT,
    job_id             TEXT,
    version            INTEGER NOT NULL,
    jd_id              TEXT NOT NULL,
    jd_version         INTEGER NOT NULL,
    job_level          TEXT,
    status             TEXT NOT NULL,
    source_event       TEXT,
    recorded_at        TEXT NOT NULL,
    recorded_by        TEXT NOT NULL,
    UNIQUE(tenant_id, role_key, version)
);
"""


def setup(db: sqlite3.Connection) -> None:
    db.executescript(CANONICAL_DDL)
    db.executescript(JD_REVIEW_DDL)
    for table in (
        "persons",
        "employments",
        "positions",
        "org_units",
        "placements",
        "compensations",
        "work_locations_v2",
        "benefit_enrollments",
        "scheduled_leaves",
    ):
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if "tenant_id" not in columns:
            db.execute(
                f"ALTER TABLE {table} "
                "ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'demo-co'"
            )
    employment_columns = {
        row[1] for row in db.execute("PRAGMA table_info(employments)")
    }
    if "termination_reason_code" not in employment_columns:
        db.execute(
            "ALTER TABLE employments ADD COLUMN termination_reason_code TEXT"
        )
    db.executescript("""
        CREATE INDEX IF NOT EXISTS idx_persons_tenant_person ON persons(tenant_id, person_id);
        CREATE INDEX IF NOT EXISTS idx_employments_tenant_person ON employments(tenant_id, person_id);
        CREATE INDEX IF NOT EXISTS idx_placements_tenant_person ON placements(tenant_id, person_id);
        CREATE INDEX IF NOT EXISTS idx_comp_tenant_person ON compensations(tenant_id, person_id);
        CREATE INDEX IF NOT EXISTS idx_locations_tenant_person ON work_locations_v2(tenant_id, person_id);
        CREATE INDEX IF NOT EXISTS idx_leaves_tenant_person ON scheduled_leaves(tenant_id, person_id);
    """)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _reviewed_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    if not isinstance(value, str):
        raise ValueError("last_reviewed_at must be an ISO date or timestamp")
    try:
        try:
            return date.fromisoformat(value)
        except ValueError:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.date()
    except ValueError:
        raise ValueError("last_reviewed_at must be an ISO date or timestamp")


def _role_key(role: Optional[str], job_id: Optional[str]) -> Optional[str]:
    if role:
        return f"role:{role}"
    if job_id:
        return f"job:{job_id}"
    return None


def _record_role_evolution(
    db: sqlite3.Connection,
    *,
    tenant_id: str,
    jd_id: str,
    job_id: Optional[str],
    role: Optional[str],
    jd_version: int,
    job_level: Optional[str],
    status: str,
    source_event: Optional[str],
    reviewed_by: str,
    recorded_at: str,
) -> Optional[int]:
    role_key = _role_key(role, job_id)
    if role_key is None:
        return None

    previous = db.execute(
        """
        SELECT version, jd_id, jd_version, job_level, status
        FROM role_evolution_versions
        WHERE tenant_id = ? AND role_key = ?
        ORDER BY version DESC LIMIT 1
        """,
        (tenant_id, role_key),
    ).fetchone()
    snapshot = (jd_id, jd_version, job_level, status)
    if previous and (
        previous["jd_id"], previous["jd_version"], previous["job_level"],
        previous["status"],
    ) == snapshot:
        return int(previous["version"])

    version = (int(previous["version"]) + 1) if previous else 1
    db.execute(
        """
        INSERT INTO role_evolution_versions(
            tenant_id, role_key, role, job_id, version, jd_id, jd_version,
            job_level, status, source_event, recorded_at, recorded_by
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            tenant_id, role_key, role, job_id, version, jd_id, jd_version,
            job_level, status, source_event, recorded_at, reviewed_by,
        ),
    )
    return version


def record_jd_review(
    db: sqlite3.Connection,
    review: dict,
    *,
    tenant_id: str,
    actor_id: str,
) -> dict:
    """Append a JD review and a role-evolution snapshot without editing its template."""
    if not isinstance(review, dict):
        raise ValueError("JD review must be an object")
    jd_id = review.get("jd_id")
    job_id = review.get("job_id")
    role = review.get("role")
    jd_version = review.get("jd_version")
    status = review.get("status")
    reviewed_by = review.get("reviewed_by") or actor_id
    last_reviewed_at = review.get("last_reviewed_at") or datetime.now(
        timezone.utc
    ).isoformat()
    source_event = review.get("source_event")
    job_id = str(job_id) if job_id is not None else None

    if jd_id in (None, "") and job_id:
        jd_id = job_id
    if not isinstance(jd_id, (str, int)) or not str(jd_id).strip():
        raise ValueError("jd_id or job_id is required")
    if not isinstance(jd_version, int) or isinstance(jd_version, bool) or jd_version < 1:
        raise ValueError("jd_version must be a positive integer")
    if role is not None and (
        not isinstance(role, str) or not role.strip() or len(role) > 200
    ):
        raise ValueError("role must be 1-200 characters")
    if job_id is not None and (not job_id.strip() or len(job_id) > 100):
        raise ValueError("job_id must be 1-100 characters")
    if status not in ("ACTIVE", "INACTIVE", "Draft", "Approved"):
        raise ValueError("status must be ACTIVE, INACTIVE, Draft, or Approved")
    if not isinstance(reviewed_by, str) or not reviewed_by.strip():
        raise ValueError("reviewed_by is required")
    reviewed_date = _reviewed_date(last_reviewed_at)
    if reviewed_date is None:
        raise ValueError("last_reviewed_at is required")
    if source_event is not None and (
        not isinstance(source_event, str) or not source_event.strip()
    ):
        raise ValueError("source_event must be non-empty text")
    job_level = review.get("job_level")
    if job_level is not None and (
        not isinstance(job_level, str) or not job_level.strip() or len(job_level) > 100
    ):
        raise ValueError("job_level must be 1-100 characters")

    jd_id = str(jd_id).strip()
    role = role.strip() if role else None
    reviewed_by = reviewed_by.strip()
    status = status.upper()
    if source_event:
        source_event = source_event.strip()
    db.execute(
        """
        INSERT INTO jd_reviews(
            tenant_id, jd_id, job_id, role, jd_version, job_level, status,
            source_event, last_reviewed_at, reviewed_by
        ) VALUES (?,?,?,?,?,?,?,?,?,?)
        """,
        (
            tenant_id, jd_id, job_id, role, jd_version, job_level, status,
            source_event, last_reviewed_at, reviewed_by,
        ),
    )
    evolution_version = _record_role_evolution(
        db,
        tenant_id=tenant_id,
        jd_id=jd_id,
        job_id=job_id,
        role=role,
        jd_version=jd_version,
        job_level=job_level,
        status=status,
        source_event=source_event,
        reviewed_by=reviewed_by,
        recorded_at=last_reviewed_at,
    )
    return {
        "jd_id": jd_id,
        "job_id": job_id,
        "role": role,
        "jd_version": jd_version,
        "job_level": job_level,
        "status": status,
        "source_event": source_event,
        "last_reviewed_at": last_reviewed_at,
        "reviewed_by": reviewed_by,
        "role_evolution_version": evolution_version,
    }


def _find_jd_review(db: sqlite3.Connection, tenant_id: str, payload: dict):
    jd_id = payload.get("jd_id")
    job_id = payload.get("job_id")
    role = payload.get("role")
    jd_version = payload.get("jd_version")
    clauses = ["tenant_id = ?"]
    params: list[Any] = [tenant_id]
    if jd_id is not None:
        clauses.append("jd_id = ?")
        params.append(str(jd_id))
    elif job_id is not None:
        clauses.append("(job_id = ? OR jd_id = ?)")
        params.extend((str(job_id), str(job_id)))
    elif role:
        clauses.append("role = ?")
        params.append(role)
    else:
        return None
    if jd_version is not None:
        try:
            version = int(jd_version)
        except (TypeError, ValueError):
            return None
        clauses.append("jd_version = ?")
        params.append(version)
    row = db.execute(
        f"""
        SELECT * FROM jd_reviews
        WHERE {' AND '.join(clauses)}
        ORDER BY last_reviewed_at DESC, review_id DESC
        LIMIT 1
        """,
        params,
    ).fetchone()
    return row


def _jd_gate(
    db: sqlite3.Connection,
    cmd: MutationCommand,
    *,
    for_hire: bool = False,
) -> dict:
    p = cmd.payload
    promotion_backfill = (
        p.get("promotion_backfill") is True
        or str(p.get("reason_code", "")).lower() == "promotion_backfill"
        or str(p.get("source_event", "")).lower() == "promotion_backfill"
    )
    if not any(
        p.get(field) not in (None, "")
        for field in (
            "jd_id", "job_id", "role", "jd_version", "job_level", "hire_level",
            "source_event",
        )
    ) and not promotion_backfill:
        return {}

    issues: list[tuple[str, str]] = []
    hire_level = p.get("hire_level")
    job_level = p.get("job_level")
    if for_hire and hire_level is not None and job_level is not None:
        if str(job_level).strip() != str(hire_level).strip():
            issues.append((
                "JD_LEVEL_MISMATCH",
                f"job_level {job_level!r} does not match hire_level {hire_level!r}",
            ))

    review = _find_jd_review(db, cmd.tenant_id, p)
    if review is None:
        issues.append(("JD_REVIEW_REQUIRED", "No matching JD review exists"))
    else:
        if review["status"] != "ACTIVE":
            issues.append(("JD_REVIEW_REQUIRED", "The JD review is not ACTIVE"))
        if not review["reviewed_by"] or not _reviewed_date(review["last_reviewed_at"]):
            issues.append(("JD_REVIEW_REQUIRED", "The JD review is incomplete"))
        if not for_hire:
            reviewed_date = _reviewed_date(review["last_reviewed_at"])
            if reviewed_date and (date.today() - reviewed_date).days > 365:
                issues.append(("JD_REVIEW_REQUIRED", "The JD review is older than 365 days"))
        if promotion_backfill and not review["source_event"]:
            issues.append((
                "JD_REVIEW_REQUIRED",
                "promotion_backfill requires a reviewed source_event",
            ))
        requested_event = p.get("source_event")
        if (
            promotion_backfill
            and requested_event
            and review["source_event"] != requested_event
        ):
            issues.append((
                "JD_REVIEW_REQUIRED",
                "The JD review does not cover this promotion_backfill source_event",
            ))

    override = p.get("jd_gate_override") is True or p.get("jd_review_override") is True
    override_reason = p.get("override_reason")
    if override and (
        not isinstance(override_reason, str) or not override_reason.strip()
    ):
        raise ValueError("JD gate override requires a non-empty override_reason")
    if issues and not override:
        code, detail = issues[0]
        raise ValueError(f"{code}: {detail}")

    result = {
        "jd_id": review["jd_id"] if review else p.get("jd_id") or p.get("job_id"),
        "jd_version": review["jd_version"] if review else p.get("jd_version"),
        "job_level": review["job_level"] if review else job_level,
        "status": review["status"] if review else None,
    }
    if override and issues:
        result["jd_gate_override"] = {
            "reason": override_reason.strip(),
            "overridden_checks": [
                {"code": code, "detail": detail} for code, detail in issues
            ],
        }
    return result


def _require(payload: dict, *keys: str) -> None:
    missing = [k for k in keys if k not in payload or payload[k] in (None, "")]
    if missing:
        raise ValueError(f"Missing required field(s): {', '.join(missing)}")


def _parse_date(value: Optional[str], field_name: str = "date") -> Optional[str]:
    if value is None:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError(f"{field_name} must be YYYY-MM-DD")


def _parse_amount(value: Any, field_name: str) -> str:
    try:
        amount = Decimal(str(value).replace(",", "").replace("$", "").strip())
        if not amount.is_finite() or amount < 0 or amount > Decimal("1000000000"):
            raise ValueError
        return format(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f")
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field_name} must be a valid pay amount")


def _close_open_version(db: sqlite3.Connection, table: str, id_col: str, entity_id: str,
                        close_date: str, id_value: str, tenant_id: str) -> None:
    """Set effective_to on the currently open version of a record."""
    db.execute(
        f"""
        UPDATE {table}
        SET effective_to = ?
        WHERE tenant_id = ? AND {id_col} = ? AND effective_to IS NULL
        """,
        (close_date, tenant_id, id_value),
    )


class LeaveConflictError(ValueError):
    """Structured terminal mutation conflict."""

    def __init__(self, person_id: str, effective_date: str, conflicts: list[dict]):
        self.conflict = {
            "code": "scheduled_leave_conflict",
            "person_id": person_id,
            "effective_date": effective_date,
            "conflicts": conflicts,
        }
        super().__init__(
            "Termination conflicts with scheduled or active employee leave"
        )


# ---------------------------------------------------------------------------
# Individual mutation handlers
# ---------------------------------------------------------------------------

def hire_employee(db: sqlite3.Connection, cmd: MutationCommand) -> dict:
    """
    Create Person + Employment + optional Position/Placement/Compensation/Location.
    Returns dict of created entity ids and snapshots for audit.
    """
    p = cmd.payload
    _require(p, "legal_name")
    jd_gate = _jd_gate(db, cmd, for_hire=True)
    reason_code = p.get("reason_code")
    if reason_code is not None and (
        not isinstance(reason_code, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", reason_code)
    ):
        raise ValueError("reason_code must be 1-64 letters, digits, '_' or '-'")

    effective = _parse_date(cmd.effective_from or p.get("hire_date"), "effective_from")
    if not effective:
        raise ValueError("hire_employee requires effective_from or payload.hire_date")

    person_id = p.get("person_id") or new_id("person_")
    employment_id = new_id("emp_")
    manager_id = p.get("reports_to_person_id")
    if p.get("position_title") and manager_id is not None:
        org_graph.validate_reports_to(
            db, cmd.tenant_id, person_id, manager_id, as_of=effective
        )

    # Person
    db.execute(
        "INSERT INTO persons(person_id, tenant_id, legal_name, preferred_name, created_at) VALUES (?,?,?,?,?)",
        (person_id, cmd.tenant_id, p["legal_name"].strip(), p.get("preferred_name"), cmd.created_at),
    )

    # Employment
    emp_type = p.get("employment_type", "full_time")
    try:
        EmploymentType(emp_type)
    except ValueError:
        raise ValueError(f"Invalid employment_type: {emp_type}")

    db.execute(
        """
        INSERT INTO employments(
            employment_id, tenant_id, person_id, status, employment_type,
            hire_date, termination_date, notes,
            effective_from, effective_to, recorded_at, recorded_by
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            employment_id, cmd.tenant_id, person_id, PersonStatus.ACTIVE.value, emp_type,
            effective, None, p.get("notes"),
            effective, None, cmd.created_at, cmd.actor_id,
        ),
    )

    result: dict[str, Any] = {
        "person_id": person_id,
        "employment_id": employment_id,
        "created": ["person", "employment"],
        "jd_gate": jd_gate,
    }
    if reason_code is not None:
        result["reason_code"] = reason_code

    # Optional compensation
    if p.get("rate"):
        pay_type = p.get("pay_type", "hourly")
        try:
            PayType(pay_type)
        except ValueError:
            raise ValueError(f"Invalid pay_type: {pay_type}")
        comp_id = new_id("comp_")
        db.execute(
            """
            INSERT INTO compensations(
                compensation_id, tenant_id, employment_id, person_id, pay_type, rate,
                currency, frequency, effective_from, effective_to, recorded_at, recorded_by
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                comp_id, cmd.tenant_id, employment_id, person_id, pay_type, str(p["rate"]),
                p.get("currency", "USD"), p.get("frequency", pay_type),
                effective, None, cmd.created_at, cmd.actor_id,
            ),
        )
        result["compensation_id"] = comp_id
        result["created"].append("compensation")

    # Optional work location
    if p.get("state"):
        loc_id = new_id("loc_")
        db.execute(
            """
            INSERT INTO work_locations_v2(
                location_id, tenant_id, employment_id, person_id, state, country, city,
                effective_from, effective_to, recorded_at, recorded_by
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                loc_id, cmd.tenant_id, employment_id, person_id, p["state"],
                p.get("country", "US"), p.get("city"),
                effective, None, cmd.created_at, cmd.actor_id,
            ),
        )
        result["location_id"] = loc_id
        result["created"].append("work_location")

    # Optional position + placement
    if p.get("position_title"):
        pos_id = new_id("pos_")
        db.execute(
            "INSERT INTO positions(position_id, tenant_id, title, job_code, description, created_at) VALUES (?,?,?,?,?,?)",
            (pos_id, cmd.tenant_id, p["position_title"], p.get("job_code"), p.get("description"), cmd.created_at),
        )
        place_id = new_id("place_")
        db.execute(
            """
            INSERT INTO placements(
                placement_id, tenant_id, employment_id, person_id, position_id, org_unit_id,
                reports_to_person_id, effective_from, effective_to, recorded_at, recorded_by
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                place_id, cmd.tenant_id, employment_id, person_id, pos_id, p.get("org_unit_id"),
                p.get("reports_to_person_id"), effective, None, cmd.created_at, cmd.actor_id,
            ),
        )
        result["position_id"] = pos_id
        result["placement_id"] = place_id
        result["created"].extend(["position", "placement"])

    return result


def schedule_leave(db: sqlite3.Connection, cmd: MutationCommand) -> dict:
    """Record tenant-scoped scheduled or active leave."""
    p = cmd.payload
    _require(p, "person_id", "leave_type", "start_date", "end_date")

    person_id = p["person_id"]
    leave_type = p["leave_type"].strip() if isinstance(p["leave_type"], str) else ""
    if not leave_type or len(leave_type) > 100:
        raise ValueError("leave_type must be 1-100 characters")

    start = _parse_date(p["start_date"], "start_date")
    end = _parse_date(p["end_date"], "end_date")
    if not start or not end:
        raise ValueError("leave dates are required")
    if end < start:
        raise ValueError("end_date must be on or after start_date")

    status = p.get("status", "scheduled")
    if status not in ("scheduled", "active", "upcoming"):
        raise ValueError("leave status must be scheduled, active, or upcoming")

    row = db.execute(
        """
        SELECT employment_id FROM employments
        WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
        ORDER BY effective_from DESC LIMIT 1
        """,
        (cmd.tenant_id, person_id),
    ).fetchone()
    if not row:
        raise ValueError(f"No open employment found for person_id={person_id}")

    leave_id = p.get("leave_id") or new_id("leave_")
    db.execute(
        """
        INSERT INTO scheduled_leaves(
            leave_id, tenant_id, person_id, employment_id, leave_type,
            start_date, end_date, status, recorded_at, recorded_by
        ) VALUES (?,?,?,?,?,?,?,?,?,?)
        """,
        (
            leave_id, cmd.tenant_id, person_id, row["employment_id"], leave_type,
            start, end, status, cmd.created_at, cmd.actor_id,
        ),
    )
    return {
        "person_id": person_id,
        "leave_id": leave_id,
        "leave_type": leave_type,
        "start_date": start,
        "end_date": end,
        "status": status,
    }


def terminate_employee(db: sqlite3.Connection, cmd: MutationCommand) -> dict:
    """
    Close the open employment version and record termination_date.
    Does not delete history.
    """
    p = cmd.payload
    _require(p, "person_id", "reason_code")
    reason_code = p["reason_code"]
    if not isinstance(reason_code, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", reason_code
    ):
        raise ValueError("reason_code must be 1-64 letters, digits, '_' or '-'")

    person_id = p["person_id"]
    effective = _parse_date(cmd.effective_from or p.get("termination_date"), "effective_from")
    if not effective:
        raise ValueError("terminate_employee requires effective_from or payload.termination_date")

    override = p.get("leave_conflict_override") is True
    override_reason = p.get("override_reason")
    if override:
        if not isinstance(override_reason, str) or not override_reason.strip():
            raise ValueError(
                "leave_conflict_override requires a non-empty override_reason"
            )
        override_reason = override_reason.strip()

    conflicts = [
        dict(row)
        for row in db.execute(
            """
            SELECT leave_id, leave_type, start_date, end_date, status
            FROM scheduled_leaves
            WHERE tenant_id = ? AND person_id = ?
              AND status IN ('scheduled', 'upcoming', 'active')
              AND end_date >= ?
            ORDER BY start_date, leave_id
            """,
            (cmd.tenant_id, person_id, effective),
        ).fetchall()
    ]
    if conflicts and not override:
        raise LeaveConflictError(person_id, effective, conflicts)

    # Find current open employment
    row = db.execute(
        """
        SELECT employment_id, status FROM employments
        WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
        ORDER BY effective_from DESC LIMIT 1
        """,
        (cmd.tenant_id, person_id),
    ).fetchone()
    if not row:
        raise ValueError(f"No open employment found for person_id={person_id}")
    if row["status"] == PersonStatus.TERMINATED.value:
        raise ValueError("Employment is already terminated")

    employment_id = row["employment_id"]

    # Close current version
    _close_open_version(
        db, "employments", "employment_id", person_id, effective,
        employment_id, cmd.tenant_id,
    )

    # Insert new terminated version
    new_emp_id = new_id("emp_")
    db.execute(
        """
        INSERT INTO employments(
            employment_id, tenant_id, person_id, status, employment_type,
            hire_date, termination_date, termination_reason_code, notes,
            effective_from, effective_to, recorded_at, recorded_by
        )
        SELECT ?, tenant_id, person_id, ?, employment_type, hire_date, ?, ?, ?,
               ?, NULL, ?, ?
        FROM employments WHERE tenant_id = ? AND employment_id = ?
        """,
        (
            new_emp_id, PersonStatus.TERMINATED.value, effective, reason_code,
            p.get("notes"),
            effective, cmd.created_at, cmd.actor_id, cmd.tenant_id, employment_id,
        ),
    )

    # Also close open compensation / placement / location versions
    for table, id_col in [
        ("compensations", "compensation_id"),
        ("placements", "placement_id"),
        ("work_locations_v2", "location_id"),
    ]:
        db.execute(
            f"""
            UPDATE {table}
            SET effective_to = ?
            WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
            """,
            (effective, cmd.tenant_id, person_id),
        )

    result = {
        "person_id": person_id,
        "employment_id": new_emp_id,
        "previous_employment_id": employment_id,
        "termination_date": effective,
        "reason_code": reason_code,
        "status": PersonStatus.TERMINATED.value,
    }
    if override:
        result["leave_conflict_override"] = {
            "reason": override_reason,
            "conflicts": conflicts,
        }
    return result


def update_compensation(db: sqlite3.Connection, cmd: MutationCommand) -> dict:
    """Close previous compensation version and open a new one."""
    p = cmd.payload
    _require(p, "person_id", "rate", "reason_code")
    jd_gate = _jd_gate(db, cmd)

    person_id = p["person_id"]
    new_rate = _parse_amount(p["rate"], "rate")
    reason_code = p["reason_code"]
    if (
        not isinstance(reason_code, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", reason_code)
    ):
        raise ValueError("reason_code must be 1-64 letters, digits, '_' or '-'")
    submitted_old_rate = (
        _parse_amount(p["old_rate"], "old_rate") if p.get("old_rate") is not None else None
    )
    effective = _parse_date(cmd.effective_from, "effective_from")
    if not effective:
        raise ValueError("update_compensation requires effective_from")

    pay_type = p.get("pay_type", "hourly")
    try:
        PayType(pay_type)
    except ValueError:
        raise ValueError(f"Invalid pay_type: {pay_type}")

    # Find current open employment
    emp = db.execute(
        """
        SELECT employment_id FROM employments
        WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL AND status = ?
        ORDER BY effective_from DESC LIMIT 1
        """,
        (cmd.tenant_id, person_id, PersonStatus.ACTIVE.value),
    ).fetchone()
    if not emp:
        raise ValueError(f"No active employment for person_id={person_id}")

    employment_id = emp["employment_id"]

    current_compensation = db.execute(
        """
        SELECT rate, currency, frequency
        FROM compensations
        WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
        ORDER BY effective_from DESC LIMIT 1
        """,
        (cmd.tenant_id, person_id),
    ).fetchone()
    previous_rate = (
        _parse_amount(current_compensation["rate"], "current rate")
        if current_compensation
        else None
    )
    if submitted_old_rate is not None:
        if previous_rate is not None and submitted_old_rate != previous_rate:
            raise ValueError("old_rate does not match the current compensation")
        previous_rate = submitted_old_rate
    if previous_rate is None:
        raise ValueError("old_rate is required when no current compensation exists")

    # Close previous open compensation
    db.execute(
        """
        UPDATE compensations
        SET effective_to = ?
        WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
        """,
        (effective, cmd.tenant_id, person_id),
    )

    comp_id = new_id("comp_")
    db.execute(
        """
        INSERT INTO compensations(
            compensation_id, tenant_id, employment_id, person_id, pay_type, rate,
            currency, frequency, effective_from, effective_to, recorded_at, recorded_by
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            comp_id, cmd.tenant_id, employment_id, person_id, pay_type, new_rate,
            p.get("currency", current_compensation["currency"] if current_compensation else "USD"),
            p.get("frequency", current_compensation["frequency"] if current_compensation else pay_type),
            effective, None, cmd.created_at, cmd.actor_id,
        ),
    )

    return {
        "person_id": person_id,
        "employment_id": employment_id,
        "compensation_id": comp_id,
        "rate": new_rate,
        "old_rate": previous_rate,
        "new_rate": new_rate,
        "pay_type": pay_type,
        "reason_code": reason_code,
        "effective_from": effective,
        "jd_gate": jd_gate,
    }


def update_work_location(db: sqlite3.Connection, cmd: MutationCommand) -> dict:
    """Close previous location version and open a new one."""
    p = cmd.payload
    _require(p, "person_id", "state")

    person_id = p["person_id"]
    effective = _parse_date(cmd.effective_from, "effective_from")
    if not effective:
        raise ValueError("update_work_location requires effective_from")

    emp = db.execute(
        """
        SELECT employment_id FROM employments
        WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
        ORDER BY effective_from DESC LIMIT 1
        """,
        (cmd.tenant_id, person_id),
    ).fetchone()
    if not emp:
        raise ValueError(f"No open employment for person_id={person_id}")

    employment_id = emp["employment_id"]

    db.execute(
        """
        UPDATE work_locations_v2
        SET effective_to = ?
        WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
        """,
        (effective, cmd.tenant_id, person_id),
    )

    loc_id = new_id("loc_")
    db.execute(
        """
        INSERT INTO work_locations_v2(
            location_id, tenant_id, employment_id, person_id, state, country, city,
            effective_from, effective_to, recorded_at, recorded_by
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            loc_id, cmd.tenant_id, employment_id, person_id, p["state"],
            p.get("country", "US"), p.get("city"),
            effective, None, cmd.created_at, cmd.actor_id,
        ),
    )

    return {
        "person_id": person_id,
        "location_id": loc_id,
        "state": p["state"],
        "effective_from": effective,
    }


def set_reports_to(db: sqlite3.Connection, cmd: MutationCommand) -> dict:
    """Create a new placement version with a validated reporting line."""
    p = cmd.payload
    _require(p, "person_id")

    person_id = p["person_id"]
    effective = _parse_date(cmd.effective_from, "effective_from")
    if not effective:
        raise ValueError("set_reports_to requires effective_from")

    placement = db.execute(
        """
        SELECT placement_id, employment_id, position_id, org_unit_id
        FROM placements
        WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
        ORDER BY effective_from DESC LIMIT 1
        """,
        (cmd.tenant_id, person_id),
    ).fetchone()
    if not placement:
        raise ValueError(f"No open placement found for person_id={person_id}")

    manager_id = p.get("reports_to_person_id")
    org_graph.validate_reports_to(
        db, cmd.tenant_id, person_id, manager_id, as_of=effective
    )

    db.execute(
        "UPDATE placements SET effective_to = ? WHERE tenant_id = ? AND placement_id = ?",
        (effective, cmd.tenant_id, placement["placement_id"]),
    )
    placement_id = new_id("place_")
    db.execute(
        """
        INSERT INTO placements(
            placement_id, tenant_id, employment_id, person_id, position_id, org_unit_id,
            reports_to_person_id, effective_from, effective_to, recorded_at, recorded_by
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            placement_id, cmd.tenant_id, placement["employment_id"], person_id,
            placement["position_id"], placement["org_unit_id"], manager_id,
            effective, None, cmd.created_at, cmd.actor_id,
        ),
    )
    return {
        "person_id": person_id,
        "placement_id": placement_id,
        "reports_to_person_id": manager_id,
        "effective_from": effective,
    }


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

HANDLERS = {
    MutationOp.HIRE_EMPLOYEE: hire_employee,
    MutationOp.SCHEDULE_LEAVE: schedule_leave,
    MutationOp.TERMINATE_EMPLOYEE: terminate_employee,
    MutationOp.UPDATE_COMPENSATION: update_compensation,
    MutationOp.UPDATE_WORK_LOCATION: update_work_location,
    MutationOp.SET_REPORTS_TO: set_reports_to,
}


def apply_mutation(db: sqlite3.Connection, cmd: MutationCommand) -> dict:
    """
    Dispatch to the correct handler.
    Raises ValueError on validation failure.
    """
    handler = HANDLERS.get(cmd.op)
    if handler is None:
        raise ValueError(f"Operation not yet implemented: {cmd.op.value}")
    return handler(db, cmd)
