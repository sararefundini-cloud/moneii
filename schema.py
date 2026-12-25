"""
Canonical effective-dated HRIS data model for Moneii.

This module defines the strict entity shapes and helpers used by the
mutation protocol, command queue, and audit log.

Design rules:
- Every person has one immutable person_id that survives hire/leave/terminate/rehire.
- All pay-affecting, job, and placement records are effective-dated.
- History is never overwritten; new versions are appended.
- Org relationships form a directed graph with cycle prevention.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Optional
import json
import uuid


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class PersonStatus(str, Enum):
    ACTIVE = "active"
    ON_LEAVE = "on_leave"
    TERMINATED = "terminated"
    REHIRED = "rehired"          # historical marker; current status is usually ACTIVE


class PayType(str, Enum):
    HOURLY = "hourly"
    SALARY = "salary"


class EmploymentType(str, Enum):
    FULL_TIME = "full_time"
    PART_TIME = "part_time"
    CONTRACT = "contract"
    TEMPORARY = "temporary"


class MutationOp(str, Enum):
    HIRE_EMPLOYEE = "hire_employee"
    SCHEDULE_LEAVE = "schedule_leave"
    TERMINATE_EMPLOYEE = "terminate_employee"
    REHIRE_EMPLOYEE = "rehire_employee"
    TRANSFER_POSITION = "transfer_position"
    UPDATE_COMPENSATION = "update_compensation"
    UPDATE_WORK_LOCATION = "update_work_location"
    ENROLL_BENEFIT = "enroll_benefit"
    CHANGE_BENEFIT = "change_benefit"
    RECORD_TIME = "record_time"
    SET_REPORTS_TO = "set_reports_to"
    CREATE_POSITION = "create_position"
    CREATE_ORG_UNIT = "create_org_unit"


# ---------------------------------------------------------------------------
# Core identifiers
# ---------------------------------------------------------------------------

def new_id(prefix: str = "") -> str:
    """Generate a stable unique identifier."""
    uid = uuid.uuid4().hex[:12]
    return f"{prefix}{uid}" if prefix else uid


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Effective-dated base
# ---------------------------------------------------------------------------

@dataclass
class EffectiveDated:
    """Mixin fields present on every versioned record.

    NOTE: Subclasses must declare their required fields BEFORE inheriting
    defaults, or use keyword-only fields. We use kw_only on this base
    so subclasses can still put required fields first.
    """
    effective_from: str = field(kw_only=True)                  # ISO date YYYY-MM-DD
    effective_to: Optional[str] = field(default=None, kw_only=True)
    recorded_at: str = field(default_factory=utc_now_iso, kw_only=True)
    recorded_by: Optional[str] = field(default=None, kw_only=True)


# ---------------------------------------------------------------------------
# Canonical entities
# ---------------------------------------------------------------------------

@dataclass
class Person:
    """
    Immutable person identifier that persists across all employment status changes.
    One Person can have multiple Employment records over time.
    """
    person_id: str                       # immutable primary key
    legal_name: str
    preferred_name: Optional[str] = None
    created_at: str = field(default_factory=utc_now_iso)


@dataclass
class Employment(EffectiveDated):
    """
    A continuous employment relationship for a Person.
    Status changes (leave, termination) are recorded as new versions
    or by closing the current version and opening a new one.
    """
    employment_id: str
    person_id: str
    status: PersonStatus
    employment_type: EmploymentType = EmploymentType.FULL_TIME
    hire_date: Optional[str] = None
    termination_date: Optional[str] = None
    notes: Optional[str] = None


@dataclass
class Position:
    """
    Job / position definition (not tied to a specific person).
    """
    position_id: str
    title: str
    job_code: Optional[str] = None       # e.g. O*NET-SOC
    description: Optional[str] = None
    created_at: str = field(default_factory=utc_now_iso)


@dataclass
class Placement(EffectiveDated):
    """
    Assignment of a Person (via Employment) to a Position and OrgUnit.
    """
    placement_id: str
    employment_id: str
    person_id: str
    position_id: str
    org_unit_id: Optional[str] = None
    reports_to_person_id: Optional[str] = None   # manager


@dataclass
class OrgUnit:
    """
    Cost center / department / business unit.
    """
    org_unit_id: str
    name: str
    parent_org_unit_id: Optional[str] = None
    cost_center_code: Optional[str] = None
    created_at: str = field(default_factory=utc_now_iso)


@dataclass
class Compensation(EffectiveDated):
    """
    Pay rate for an employment. Always effective-dated.
    """
    compensation_id: str
    employment_id: str
    person_id: str
    pay_type: PayType
    rate: str                            # Decimal as string for exactness
    currency: str = "USD"
    frequency: str = "hourly"            # hourly | biweekly | annual


@dataclass
class WorkLocation(EffectiveDated):
    """
    Work location / tax jurisdiction for an employment.
    """
    location_id: str
    employment_id: str
    person_id: str
    state: str
    country: str = "US"
    city: Optional[str] = None


@dataclass
class BenefitEnrollment(EffectiveDated):
    """
    Benefit plan enrollment.
    """
    enrollment_id: str
    employment_id: str
    person_id: str
    plan_code: str
    coverage_level: str                  # employee | employee_spouse | family ...
    status: str = "active"               # active | waived | terminated


# ---------------------------------------------------------------------------
# Mutation command envelope
# ---------------------------------------------------------------------------

@dataclass
class MutationCommand:
    """
    Canonical command that every state change must travel through.
    """
    operation_id: str                    # client-supplied or generated; used for idempotency
    op: MutationOp
    actor_id: str                        # who is performing the action
    tenant_id: str
    payload: dict                        # operation-specific fields
    effective_from: Optional[str] = None # when the change should take effect
    created_at: str = field(default_factory=utc_now_iso)
    schema_version: str = "1.0"


@dataclass
class AuditEvent:
    """
    Append-only record of every accepted mutation.
    """
    event_id: str
    operation_id: str
    tenant_id: str
    op: str
    actor_id: str
    entity_type: str
    entity_id: str
    effective_date: Optional[str]
    recorded_at: str
    schema_version: str
    before: Optional[dict] = None
    after: Optional[dict] = None
    detail: Optional[str] = None


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------

def to_dict(obj: Any) -> dict:
    """Convert dataclass (including nested Enums) to a plain JSON-serializable dict."""
    if obj is None:
        return None
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, Decimal):
        return str(obj)
    if hasattr(obj, "__dataclass_fields__"):
        result = {}
        for k, v in asdict(obj).items():
            result[k] = to_dict(v)
        return result
    if isinstance(obj, (list, tuple)):
        return [to_dict(i) for i in obj]
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    return obj


def command_from_dict(data: dict) -> MutationCommand:
    """Validate and build a MutationCommand from a raw dict (e.g. API body)."""
    if not isinstance(data, dict):
        raise ValueError("Command must be a JSON object")

    op_raw = data.get("op")
    if not op_raw:
        raise ValueError("op is required")
    try:
        op = MutationOp(op_raw)
    except ValueError:
        raise ValueError(f"Unknown operation: {op_raw}")

    operation_id = data.get("operation_id") or new_id("op_")
    actor_id = data.get("actor_id")
    if not actor_id or not isinstance(actor_id, str):
        raise ValueError("actor_id is required")

    tenant_id = data.get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("tenant_id is required")

    payload = data.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    effective_from = data.get("effective_from")
    if effective_from is not None:
        try:
            date.fromisoformat(effective_from)
        except ValueError:
            raise ValueError("effective_from must be YYYY-MM-DD")

    return MutationCommand(
        operation_id=operation_id,
        op=op,
        actor_id=actor_id.strip(),
        tenant_id=tenant_id.strip(),
        payload=payload,
        effective_from=effective_from,
        schema_version=str(data.get("schema_version", "1.0")),
    )


# ---------------------------------------------------------------------------
# Example shapes (for documentation / tests)
# ---------------------------------------------------------------------------

EXAMPLE_HIRE = {
    "operation_id": "op_demo_hire_001",
    "op": "hire_employee",
    "actor_id": "admin",
    "tenant_id": "demo-co",
    "effective_from": "2026-01-15",
    "payload": {
        "legal_name": "Alex Example",
        "reason_code": "new_hire",
        "preferred_name": "Alex",
        "employment_type": "full_time",
        "pay_type": "hourly",
        "rate": "25.00",
        "position_title": "Analyst",
        "org_unit_name": "Operations",
        "state": "Indiana",
        "reports_to_person_id": None
    }
}

EXAMPLE_TERMINATE = {
    "operation_id": "op_demo_term_001",
    "op": "terminate_employee",
    "actor_id": "hr_staff_1",
    "tenant_id": "demo-co",
    "effective_from": "2026-03-14",
    "payload": {
        "person_id": "person_xxxxxxxxxxxx",
        "employment_id": "emp_xxxxxxxxxxxx",
        "reason_code": "voluntary_resignation",
        "notes": "Final day before planned leave"
    }
}

EXAMPLE_UPDATE_COMP = {
    "operation_id": "op_demo_raise_001",
    "op": "update_compensation",
    "actor_id": "admin",
    "effective_from": "2026-04-01",
    "payload": {
        "person_id": "person_xxxxxxxxxxxx",
        "employment_id": "emp_xxxxxxxxxxxx",
        "pay_type": "hourly",
        "old_rate": "25.00",
        "rate": "28.50",
        "reason_code": "merit_increase",
        "currency": "USD"
    }
}
