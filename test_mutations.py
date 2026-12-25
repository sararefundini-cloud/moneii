"""
Verification tests for the canonical mutation layer.

Covers the five required scenarios:
1. Out-of-order lifecycle (terminate / update before hire → pending, then flush)
2. Idempotency (same operation_id applied only once)
3. Effective-dated retroactivity (historical query before/after a change)
4. Org-hierarchy cycle rejection
5. Malformed / unauthorized mutation rejection without corrupting state
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

import audit_log
import command_queue
import mutations
import org_graph
import reconciliation
from schema import MutationOp, new_id


def _fresh_db() -> sqlite3.Connection:
    """In-memory DB with the canonical schema initialized."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    command_queue.setup(db)
    return db


class MutationLayerTests(unittest.TestCase):

    def setUp(self):
        self.db = _fresh_db()

    def tearDown(self):
        self.db.close()

    # ------------------------------------------------------------------
    # 1. Out-of-order lifecycle
    # ------------------------------------------------------------------
    def test_out_of_order_terminate_then_hire(self):
        """terminate before hire is buffered; hire flushes it."""
        person_id = "person_order_test"

        # Terminate references a person that does not exist yet
        term = command_queue.submit(self.db, {
            "operation_id": "op_term_early",
            "op": "terminate_employee",
            "actor_id": "admin",
            "effective_from": "2026-06-01",
            "payload": {"person_id": person_id, "notes": "early term"},
        }, role="admin")
        self.assertEqual(term["status"], "pending")
        self.assertEqual(len(command_queue.list_pending(self.db)), 1)

        # Hire the person — should flush the pending terminate
        hire = command_queue.submit(self.db, {
            "operation_id": "op_hire_1",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {
                "person_id": person_id,
                "legal_name": "Order Test",
                "rate": "20.00",
                "pay_type": "hourly",
                "state": "Indiana",
            },
        }, role="admin")
        self.assertEqual(hire["status"], "applied")
        self.assertTrue(any(f.get("status") == "applied" for f in hire.get("flushed", [])))

        # Pending queue should be empty
        self.assertEqual(len(command_queue.list_pending(self.db)), 0)

        # Person should now be terminated
        emp = self.db.execute(
            "SELECT status FROM employments WHERE person_id=? AND effective_to IS NULL",
            (person_id,),
        ).fetchone()
        self.assertIsNotNone(emp)
        self.assertEqual(emp["status"], "terminated")

    # ------------------------------------------------------------------
    # 2. Idempotency
    # ------------------------------------------------------------------
    def test_idempotent_update_compensation(self):
        """Replaying the exact same operation_id only applies once."""
        # Hire first
        hire = command_queue.submit(self.db, {
            "operation_id": "op_hire_idem",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {
                "legal_name": "Idem Person",
                "rate": "25.00",
                "pay_type": "hourly",
            },
        }, role="admin")
        self.assertEqual(hire["status"], "applied")
        person_id = hire["result"]["person_id"]

        payload = {
            "operation_id": "op_raise_once",
            "op": "update_compensation",
            "actor_id": "admin",
            "effective_from": "2026-04-01",
            "payload": {
                "person_id": person_id,
                "rate": "30.00",
                "pay_type": "hourly",
            },
        }

        first = command_queue.submit(self.db, payload, role="admin")
        self.assertEqual(first["status"], "applied")

        second = command_queue.submit(self.db, payload, role="admin")
        self.assertEqual(second["status"], "duplicate")

        # Only one open compensation version at the new rate
        rows = self.db.execute(
            "SELECT rate FROM compensations WHERE person_id=? AND effective_to IS NULL",
            (person_id,),
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["rate"], "30.00")

        # Only one audit event for that operation_id
        events = audit_log.get_by_operation(self.db, "op_raise_once")
        self.assertEqual(len(events), 1)

    # ------------------------------------------------------------------
    # 3. Effective-dated retroactivity
    # ------------------------------------------------------------------
    def test_effective_dated_historical_query(self):
        """Querying before and after a mid-period change returns different rates."""
        hire = command_queue.submit(self.db, {
            "operation_id": "op_hire_hist",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {
                "legal_name": "Hist Person",
                "rate": "20.00",
                "pay_type": "hourly",
            },
        }, role="admin")
        person_id = hire["result"]["person_id"]

        command_queue.submit(self.db, {
            "operation_id": "op_raise_hist",
            "op": "update_compensation",
            "actor_id": "admin",
            "effective_from": "2026-07-01",
            "payload": {"person_id": person_id, "rate": "28.00", "pay_type": "hourly"},
        }, role="admin")

        # As of March → old rate
        row_before = self.db.execute(
            """
            SELECT rate FROM compensations
            WHERE person_id = ?
              AND effective_from <= '2026-03-15'
              AND (effective_to IS NULL OR effective_to > '2026-03-15')
            ORDER BY effective_from DESC LIMIT 1
            """,
            (person_id,),
        ).fetchone()
        self.assertEqual(row_before["rate"], "20.00")

        # As of August → new rate
        row_after = self.db.execute(
            """
            SELECT rate FROM compensations
            WHERE person_id = ?
              AND effective_from <= '2026-08-01'
              AND (effective_to IS NULL OR effective_to > '2026-08-01')
            ORDER BY effective_from DESC LIMIT 1
            """,
            (person_id,),
        ).fetchone()
        self.assertEqual(row_after["rate"], "28.00")

    # ------------------------------------------------------------------
    # 4. Org-hierarchy cycle rejection
    # ------------------------------------------------------------------
    def test_org_cycle_rejection(self):
        """A → B and B → A is rejected."""
        # Create two people with placements
        a = command_queue.submit(self.db, {
            "operation_id": "op_hire_a",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {
                "legal_name": "Person A",
                "position_title": "Lead",
                "rate": "40.00",
            },
        }, role="admin")
        b = command_queue.submit(self.db, {
            "operation_id": "op_hire_b",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {
                "legal_name": "Person B",
                "position_title": "Member",
                "rate": "30.00",
            },
        }, role="admin")
        pid_a = a["result"]["person_id"]
        pid_b = b["result"]["person_id"]

        # Manually set A reports to B (valid)
        self.db.execute(
            """
            UPDATE placements SET reports_to_person_id = ?
            WHERE person_id = ? AND effective_to IS NULL
            """,
            (pid_b, pid_a),
        )

        # Now B reports to A would cycle
        with self.assertRaises(ValueError) as ctx:
            org_graph.validate_reports_to(self.db, pid_b, pid_a)
        self.assertIn("cycle", str(ctx.exception).lower())

        # Self-report also rejected
        with self.assertRaises(ValueError):
            org_graph.validate_reports_to(self.db, pid_a, pid_a)

    # ------------------------------------------------------------------
    # 5. Malformed / unauthorized rejection without corruption
    # ------------------------------------------------------------------
    def test_malformed_and_unauthorized_rejected(self):
        """Bad commands are rejected; DB state stays clean."""
        before_persons = self.db.execute("SELECT count(*) FROM persons").fetchone()[0]
        before_ops = self.db.execute("SELECT count(*) FROM applied_operations").fetchone()[0]

        # Missing op
        r1 = command_queue.submit(self.db, {
            "operation_id": "op_bad_1",
            "actor_id": "admin",
            "payload": {},
        }, role="admin")
        self.assertEqual(r1["status"], "rejected")

        # Unknown op
        r2 = command_queue.submit(self.db, {
            "operation_id": "op_bad_2",
            "op": "delete_everything",
            "actor_id": "admin",
            "payload": {},
        }, role="admin")
        self.assertEqual(r2["status"], "rejected")

        # Unauthorized role
        r3 = command_queue.submit(self.db, {
            "operation_id": "op_bad_3",
            "op": "hire_employee",
            "actor_id": "someone",
            "effective_from": "2026-01-01",
            "payload": {"legal_name": "Should Fail"},
        }, role="approver")  # approver cannot hire
        self.assertEqual(r3["status"], "rejected")
        self.assertIn("not allowed", r3["error"].lower())

        # Terminate non-existent person → pending (not corruption)
        r4 = command_queue.submit(self.db, {
            "operation_id": "op_bad_4",
            "op": "terminate_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {"person_id": "person_does_not_exist"},
        }, role="admin")
        self.assertEqual(r4["status"], "pending")

        after_persons = self.db.execute("SELECT count(*) FROM persons").fetchone()[0]
        after_ops = self.db.execute("SELECT count(*) FROM applied_operations").fetchone()[0]

        self.assertEqual(before_persons, after_persons)
        self.assertEqual(before_ops, after_ops)

    # ------------------------------------------------------------------
    # Bonus: append-only enforcement
    # ------------------------------------------------------------------
    def test_audit_log_rejects_update_and_delete(self):
        hire = command_queue.submit(self.db, {
            "operation_id": "op_audit_protect",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {"legal_name": "Protect Me", "rate": "10.00"},
        }, role="admin")
        self.assertEqual(hire["status"], "applied")

        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE audit_events SET detail = 'tampered'")

        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM audit_events")

        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM applied_operations")

    # ------------------------------------------------------------------
    # Bonus: reconciliation runs cleanly on empty / simple data
    # ------------------------------------------------------------------
    def test_reconciliation_runs(self):
        report = reconciliation.run_reconciliation(self.db)
        self.assertIn("summary", report)
        self.assertIn("total_issues", report["summary"])


if __name__ == "__main__":
    unittest.main()
