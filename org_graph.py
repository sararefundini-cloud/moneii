"""
Org graph for Moneii: reporting lines + cycle prevention.

A person may report to at most one manager at any point in time.
The relationship is effective-dated (via the placements table).
This module provides:

- Cycle detection (A → B → … → A is rejected)
- Current manager lookup
- Subordinate tree walk
- Validation helper used by the mutation layer
"""

from __future__ import annotations

import sqlite3
from typing import Optional


# ---------------------------------------------------------------------------
# Cycle detection
# ---------------------------------------------------------------------------

def would_create_cycle(
    db: sqlite3.Connection,
    tenant_id: str,
    person_id: str,
    new_manager_id: Optional[str],
    *,
    as_of: Optional[str] = None,
) -> bool:
    """
    Return True if setting person_id.reports_to = new_manager_id
    would introduce a cycle in the reporting graph.

    Walks upward from new_manager_id. If we ever reach person_id,
    a cycle would be formed.
    """
    if not new_manager_id:
        return False
    if new_manager_id == person_id:
        return True  # direct self-report

    visited: set[str] = set()
    current = new_manager_id

    while current:
        if current == person_id:
            return True
        if current in visited:
            # Already-existing cycle in the data; treat as unsafe
            return True
        visited.add(current)
        current = _current_manager(db, tenant_id, current, as_of=as_of)

    return False


def _current_manager(
    db: sqlite3.Connection,
    tenant_id: str,
    person_id: str,
    *,
    as_of: Optional[str] = None,
) -> Optional[str]:
    """
    Return the manager person_id that is effective on as_of
    (or the open-ended current manager if as_of is None).
    """
    if as_of:
        row = db.execute(
            """
            SELECT reports_to_person_id
            FROM placements
            WHERE tenant_id = ? AND person_id = ?
              AND effective_from <= ?
              AND (effective_to IS NULL OR effective_to > ?)
            ORDER BY effective_from DESC
            LIMIT 1
            """,
            (tenant_id, person_id, as_of, as_of),
        ).fetchone()
    else:
        row = db.execute(
            """
            SELECT reports_to_person_id
            FROM placements
            WHERE tenant_id = ? AND person_id = ?
              AND effective_to IS NULL
            ORDER BY effective_from DESC
            LIMIT 1
            """,
            (tenant_id, person_id),
        ).fetchone()

    if row is None:
        return None
    return row["reports_to_person_id"]


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------

def get_manager(
    db: sqlite3.Connection,
    tenant_id: str,
    person_id: str,
    *,
    as_of: Optional[str] = None,
) -> Optional[str]:
    """Current (or historical) manager of a person."""
    return _current_manager(db, tenant_id, person_id, as_of=as_of)


def get_direct_reports(
    db: sqlite3.Connection,
    tenant_id: str,
    manager_id: str,
    *,
    as_of: Optional[str] = None,
) -> list[str]:
    """Person ids that report directly to manager_id."""
    if as_of:
        rows = db.execute(
            """
            SELECT person_id FROM placements
            WHERE tenant_id = ? AND reports_to_person_id = ?
              AND effective_from <= ?
              AND (effective_to IS NULL OR effective_to > ?)
            """,
            (tenant_id, manager_id, as_of, as_of),
        ).fetchall()
    else:
        rows = db.execute(
            """
            SELECT person_id FROM placements
            WHERE tenant_id = ? AND reports_to_person_id = ?
              AND effective_to IS NULL
            """,
            (tenant_id, manager_id),
        ).fetchall()
    return [r["person_id"] for r in rows]


def get_all_subordinates(
    db: sqlite3.Connection,
    tenant_id: str,
    manager_id: str,
    *,
    as_of: Optional[str] = None,
    max_depth: int = 20,
) -> list[str]:
    """
    All transitive subordinates (BFS).
    max_depth guards against pathological data.
    """
    result: list[str] = []
    frontier = [manager_id]
    seen = {manager_id}
    depth = 0

    while frontier and depth < max_depth:
        next_frontier = []
        for mid in frontier:
            for report in get_direct_reports(db, tenant_id, mid, as_of=as_of):
                if report not in seen:
                    seen.add(report)
                    result.append(report)
                    next_frontier.append(report)
        frontier = next_frontier
        depth += 1

    return result


def validate_reports_to(
    db: sqlite3.Connection,
    tenant_id: str,
    person_id: str,
    new_manager_id: Optional[str],
    *,
    as_of: Optional[str] = None,
) -> None:
    """
    Raise ValueError if the proposed reporting relationship is invalid.
    Call this before writing a placement change.
    """
    if new_manager_id is None:
        return  # clearing the manager is always allowed

    # Manager must exist
    row = db.execute(
        "SELECT 1 FROM persons WHERE tenant_id = ? AND person_id = ? LIMIT 1",
        (tenant_id, new_manager_id),
    ).fetchone()
    if not row:
        raise ValueError(f"Manager person_id={new_manager_id} does not exist")

    if would_create_cycle(db, tenant_id, person_id, new_manager_id, as_of=as_of):
        raise ValueError(
            f"Setting reports_to={new_manager_id} for person_id={person_id} "
            "would create a reporting cycle"
        )


def org_snapshot(
    db: sqlite3.Connection,
    tenant_id: str,
    *,
    as_of: Optional[str] = None,
) -> list[dict]:
    """
    Simple flat snapshot of current (or historical) reporting lines.
    Useful for reconciliation and tests.
    """
    if as_of:
        rows = db.execute(
            """
            SELECT person_id, reports_to_person_id, position_id, org_unit_id,
                   effective_from, effective_to
            FROM placements
            WHERE tenant_id = ?
              AND effective_from <= ?
              AND (effective_to IS NULL OR effective_to > ?)
            ORDER BY person_id
            """,
            (tenant_id, as_of, as_of),
        ).fetchall()
    else:
        rows = db.execute(
            """
            SELECT person_id, reports_to_person_id, position_id, org_unit_id,
                   effective_from, effective_to
            FROM placements
            WHERE tenant_id = ? AND effective_to IS NULL
            ORDER BY person_id
            """, (tenant_id,)
        ).fetchall()
    return [dict(r) for r in rows]
