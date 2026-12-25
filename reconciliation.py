"""
Slow-path reconciliation for Moneii.

Runs offline / on a schedule (or on demand) to detect:
- Overlapping effective-dated records
- Orphaned org / placement nodes
- Terminated employees with open compensation or location versions
- Basic discrepancy summary

This does NOT mutate state. It only reports.
"""

from __future__ import annotations

import sqlite3
from typing import Any


def _rows(db: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in db.execute(sql, params).fetchall()]


def find_overlapping_effective_dates(
    db: sqlite3.Connection, tenant_id: str
) -> list[dict]:
    """
    Find pairs of versions for the same person that have overlapping
    effective date ranges in compensations, placements, and work_locations_v2.
    """
    issues = []
    for table, id_col in [
        ("compensations", "compensation_id"),
        ("placements", "placement_id"),
        ("work_locations_v2", "location_id"),
        ("employments", "employment_id"),
    ]:
        # Self-join looking for overlaps on the same person
        sql = f"""
        SELECT a.person_id,
               a.{id_col} AS id_a, a.effective_from AS from_a, a.effective_to AS to_a,
               b.{id_col} AS id_b, b.effective_from AS from_b, b.effective_to AS to_b
        FROM {table} a
        JOIN {table} b
          ON a.tenant_id = b.tenant_id
         AND a.person_id = b.person_id
         AND a.{id_col} < b.{id_col}
         AND a.effective_from < COALESCE(b.effective_to, '9999-12-31')
         AND b.effective_from < COALESCE(a.effective_to, '9999-12-31')
        WHERE a.tenant_id = ?
        """
        try:
            for row in _rows(db, sql, (tenant_id,)):
                issues.append({
                    "type": "overlapping_effective_dates",
                    "table": table,
                    **row,
                })
        except sqlite3.OperationalError:
            # Table may not exist yet in a fresh demo DB
            pass
    return issues


def find_orphaned_placements(
    db: sqlite3.Connection, tenant_id: str
) -> list[dict]:
    """Placements that reference a missing person or position."""
    issues = []
    try:
        for row in _rows(db, """
            SELECT p.placement_id, p.person_id, p.position_id
            FROM placements p
            LEFT JOIN persons pe
              ON pe.tenant_id = p.tenant_id AND pe.person_id = p.person_id
            WHERE p.tenant_id = ? AND pe.person_id IS NULL
        """, (tenant_id,)):
            issues.append({"type": "orphaned_placement_person", **row})

        for row in _rows(db, """
            SELECT p.placement_id, p.person_id, p.position_id
            FROM placements p
            LEFT JOIN positions pos
              ON pos.tenant_id = p.tenant_id AND pos.position_id = p.position_id
            WHERE p.tenant_id = ? AND pos.position_id IS NULL
        """, (tenant_id,)):
            issues.append({"type": "orphaned_placement_position", **row})
    except sqlite3.OperationalError:
        pass
    return issues


def find_open_versions_after_termination(
    db: sqlite3.Connection, tenant_id: str
) -> list[dict]:
    """
    Terminated employments that still have open (effective_to IS NULL)
    compensation, placement, or location versions.
    """
    issues = []
    try:
        terminated = _rows(db, """
            SELECT person_id, employment_id, termination_date, effective_from
            FROM employments
            WHERE tenant_id = ? AND status = 'terminated' AND effective_to IS NULL
        """, (tenant_id,))
        for emp in terminated:
            pid = emp["person_id"]
            for table in ("compensations", "placements", "work_locations_v2"):
                open_rows = _rows(db, f"""
                    SELECT * FROM {table}
                    WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
                """, (tenant_id, pid))
                for r in open_rows:
                    issues.append({
                        "type": "open_version_after_termination",
                        "table": table,
                        "person_id": pid,
                        "termination_date": emp.get("termination_date"),
                        "open_record": r,
                    })
    except sqlite3.OperationalError:
        pass
    return issues


def find_missing_persons_in_legacy(db: sqlite3.Connection) -> list[dict]:
    """
    Optional bridge check: legacy employees table vs new persons table.
    """
    issues = []
    try:
        # Only meaningful once the canonical model is populated
        legacy = {r["id"] for r in _rows(db, "SELECT id FROM employees")}
        modern = {r["person_id"] for r in _rows(db, "SELECT person_id FROM persons")}
        # This is informational only — the two models coexist during migration
        only_legacy = legacy - modern
        for eid in sorted(only_legacy):
            issues.append({
                "type": "legacy_only_employee",
                "employee_id": eid,
                "detail": "Exists in legacy employees table but not in canonical persons",
            })
    except sqlite3.OperationalError:
        pass
    return issues


def run_reconciliation(
    db: sqlite3.Connection, tenant_id: str
) -> dict[str, Any]:
    """
    Execute all checks and return a structured discrepancy report.
    """
    overlaps = find_overlapping_effective_dates(db, tenant_id)
    orphans = find_orphaned_placements(db, tenant_id)
    open_after_term = find_open_versions_after_termination(db, tenant_id)

    all_issues = overlaps + orphans + open_after_term

    return {
        "summary": {
            "overlapping_effective_dates": len(overlaps),
            "orphaned_placements": len(orphans),
            "open_versions_after_termination": len(open_after_term),
            "legacy_only_employees": None,
            "total_issues": len(all_issues),
        },
        "legacy_check": "Not run; legacy employee data is outside tenant isolation.",
        "issues": all_issues,
    }
