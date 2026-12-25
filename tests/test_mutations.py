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
import json
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import audit_log
import command_queue
import job_descriptions
import mutations
import org_graph
import reconciliation
from schema import MutationOp, command_from_dict, new_id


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

    def _submit(self, raw, *, role="hr_staff"):
        command = {"tenant_id": "demo-co", **raw}
        return command_queue.submit(self.db, command, role=role)

    def _record_jd_review(
        self,
        *,
        tenant_id="tenant-a",
        jd_id="jd-1",
        job_id="job-1",
        role_name="Analyst",
        jd_version=1,
        job_level="L3",
        status="ACTIVE",
        source_event="jd_review",
        last_reviewed_at=None,
    ):
        return mutations.record_jd_review(
            self.db,
            {
                "jd_id": jd_id,
                "job_id": job_id,
                "role": role_name,
                "jd_version": jd_version,
                "job_level": job_level,
                "status": status,
                "source_event": source_event,
                "last_reviewed_at": last_reviewed_at or date.today().isoformat(),
                "reviewed_by": "jd_reviewer",
            },
            tenant_id=tenant_id,
            actor_id="jd_reviewer",
        )

    def _jd_hire(self, *, person_id, operation_id, tenant_id="tenant-a", **extra):
        payload = {
            "person_id": person_id,
            "legal_name": "JD Gate Person",
            "reason_code": "new_hire",
            "jd_id": "jd-1",
            "job_id": "job-1",
            "role": "Analyst",
            "jd_version": 1,
            "job_level": "L3",
            "hire_level": "L3",
            "rate": "25.00",
            "pay_type": "hourly",
        }
        payload.update(extra)
        return self._submit({
            "tenant_id": tenant_id,
            "operation_id": operation_id,
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": payload,
        }, role="admin")

    def tearDown(self):
        self.db.close()

    def test_setup_migrates_pending_commands_table(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE persons (
                person_id TEXT PRIMARY KEY,
                legal_name TEXT NOT NULL,
                preferred_name TEXT,
                created_at TEXT NOT NULL
            );
            INSERT INTO persons VALUES ('person_legacy', 'Legacy', NULL, '2026-01-01');
            CREATE TABLE applied_operations (
                operation_id TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL,
                op TEXT NOT NULL,
                actor_id TEXT NOT NULL
            );
            INSERT INTO applied_operations VALUES (
                'op_legacy_audit', '2026-01-01', 'hire_employee', 'admin'
            );
            CREATE TABLE audit_events (
                event_id TEXT PRIMARY KEY,
                operation_id TEXT NOT NULL,
                op TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                effective_date TEXT,
                recorded_at TEXT NOT NULL,
                schema_version TEXT NOT NULL,
                before_json TEXT,
                after_json TEXT,
                detail TEXT,
                FOREIGN KEY (operation_id) REFERENCES applied_operations(operation_id)
            );
            INSERT INTO audit_events VALUES (
                'evt_legacy', 'op_legacy_audit', 'hire_employee', 'admin',
                'person', 'person_legacy', '2026-01-01', '2026-01-01',
                '1.0', NULL, NULL, 'legacy event'
            );
            CREATE TABLE pending_commands (
                operation_id TEXT PRIMARY KEY,
                op TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                effective_from TEXT,
                created_at TEXT NOT NULL,
                depends_on TEXT,
                reason TEXT
            );
            INSERT INTO pending_commands VALUES (
                'op_legacy_pending', 'terminate_employee', 'admin', '{}',
                '2026-06-01', '2026-01-01', 'person_legacy', 'legacy'
            );
        """)

        command_queue.setup(db)

        pending = db.execute(
            "SELECT actor_role, tenant_id FROM pending_commands WHERE operation_id = ?",
            ("op_legacy_pending",),
        ).fetchone()
        self.assertEqual(pending["actor_role"], "hr_staff")
        self.assertEqual(pending["tenant_id"], "demo-co")
        self.assertEqual(
            db.execute(
                "SELECT tenant_id FROM persons WHERE person_id = 'person_legacy'"
            ).fetchone()["tenant_id"],
            "demo-co",
        )
        self.assertEqual(
            db.execute(
                "SELECT tenant_id FROM applied_operations WHERE operation_id = 'op_legacy_audit'"
            ).fetchone()["tenant_id"],
            "demo-co",
        )
        self.assertEqual(
            audit_log.list_events(db, tenant_id="demo-co")[0]["detail"],
            "legacy event",
        )

    # ------------------------------------------------------------------
    # 1. Out-of-order lifecycle
    # ------------------------------------------------------------------
    def test_out_of_order_terminate_then_hire(self):
        """terminate before hire is buffered; hire flushes it."""
        person_id = "person_order_test"

        # Terminate references a person that does not exist yet
        term_command = {
            "operation_id": "op_term_early",
            "op": "terminate_employee",
            "actor_id": "admin",
            "effective_from": "2026-06-01",
            "payload": {
                "person_id": person_id,
                "reason_code": "voluntary_resignation",
                "notes": "early term",
            },
        }
        term = self._submit(term_command, role="admin")
        self.assertEqual(term["status"], "pending")
        pending = command_queue.list_pending(self.db, "demo-co")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["actor_role"], "admin")

        duplicate = self._submit(term_command, role="admin")
        self.assertEqual(duplicate["status"], "duplicate")
        self.assertEqual(len(command_queue.list_pending(self.db, "demo-co")), 1)

        # Hire the person — should flush the pending terminate
        with patch.object(
            command_queue, "_check_rbac", wraps=command_queue._check_rbac
        ) as check_rbac:
            hire = self._submit({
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
            }, role="hr_staff")
        self.assertEqual(
            [call.args[1] for call in check_rbac.call_args_list],
            ["hr_staff", "admin"],
        )
        self.assertEqual(hire["status"], "applied")
        self.assertTrue(any(f.get("status") == "applied" for f in hire.get("flushed", [])))

        # Pending queue should be empty
        self.assertEqual(len(command_queue.list_pending(self.db, "demo-co")), 0)

        # Person should now be terminated
        emp = self.db.execute(
            "SELECT status FROM employments WHERE person_id=? AND effective_to IS NULL",
            (person_id,),
        ).fetchone()
        self.assertIsNotNone(emp)
        self.assertEqual(emp["status"], "terminated")

    def test_successful_hire_records_effective_date_and_reason_code(self):
        result = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_hire_reason",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-06-01",
            "payload": {
                "person_id": "person_hire_reason",
                "legal_name": "Hire Reason Person",
                "reason_code": "new_hire",
            },
        }, role="admin")

        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["result"]["reason_code"], "new_hire")
        employment = self.db.execute(
            """
            SELECT status, hire_date, effective_from
            FROM employments
            WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
            """,
            ("tenant-a", "person_hire_reason"),
        ).fetchone()
        self.assertEqual(
            (employment["status"], employment["hire_date"], employment["effective_from"]),
            ("active", "2026-06-01", "2026-06-01"),
        )

    def test_hire_records_tenant_scoped_audit_event(self):
        result = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_hire_audit",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-07-01",
            "payload": {
                "person_id": "person_hire_audit",
                "legal_name": "Hire Audit Person",
                "reason_code": "new_hire",
            },
        }, role="admin")
        self.assertEqual(result["status"], "applied")

        event = self.db.execute(
            """
            SELECT tenant_id, effective_date, after_json
            FROM audit_events WHERE operation_id = ?
            """,
            ("op_hire_audit",),
        ).fetchone()
        self.assertEqual(event["tenant_id"], "tenant-a")
        self.assertEqual(event["effective_date"], "2026-07-01")
        self.assertEqual(json.loads(event["after_json"])["reason_code"], "new_hire")

    def test_hire_cannot_be_mutated_across_tenant_boundary(self):
        self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_cross_tenant_hire",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {
                "person_id": "person_tenant_hire",
                "legal_name": "Tenant Hire Person",
                "reason_code": "new_hire",
            },
        }, role="admin")
        result = self._submit({
            "tenant_id": "tenant-b",
            "operation_id": "op_cross_tenant_hire_term",
            "op": "terminate_employee",
            "actor_id": "admin",
            "effective_from": "2026-06-01",
            "payload": {
                "person_id": "person_tenant_hire",
                "reason_code": "involuntary",
            },
        }, role="admin")

        self.assertEqual(result["status"], "pending")
        employment = self.db.execute(
            """
            SELECT status FROM employments
            WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
            """,
            ("tenant-a", "person_tenant_hire"),
        ).fetchone()
        self.assertEqual(employment["status"], "active")
        self.assertEqual(
            audit_log.get_by_operation(
                self.db, "tenant-b", "op_cross_tenant_hire_term"
            ),
            [],
        )

    def test_termination_records_effective_date_and_reason_code(self):
        hire = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_termination_hire",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {"person_id": "person_termination", "legal_name": "Terminated Person"},
        }, role="admin")
        self.assertEqual(hire["status"], "applied")

        result = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_termination_apply",
            "op": "terminate_employee",
            "actor_id": "admin",
            "effective_from": "2026-06-01",
            "payload": {
                "person_id": "person_termination",
                "reason_code": "voluntary_resignation",
            },
        }, role="admin")

        self.assertEqual(result["status"], "applied")
        current = self.db.execute(
            """
            SELECT status, termination_date, termination_reason_code
            FROM employments
            WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
            """,
            ("tenant-a", "person_termination"),
        ).fetchone()
        self.assertEqual(
            (current["status"], current["termination_date"], current["termination_reason_code"]),
            ("terminated", "2026-06-01", "voluntary_resignation"),
        )

    def test_termination_records_tenant_scoped_audit_event(self):
        self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_audit_term_hire",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {"person_id": "person_audit_term", "legal_name": "Audit Term"},
        }, role="admin")
        result = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_audit_term",
            "op": "terminate_employee",
            "actor_id": "admin",
            "effective_from": "2026-06-01",
            "payload": {
                "person_id": "person_audit_term",
                "reason_code": "end_of_contract",
            },
        }, role="admin")

        self.assertEqual(result["status"], "applied")
        event = self.db.execute(
            """
            SELECT tenant_id, effective_date, after_json
            FROM audit_events WHERE operation_id = ?
            """,
            ("op_audit_term",),
        ).fetchone()
        self.assertEqual(event["tenant_id"], "tenant-a")
        self.assertEqual(event["effective_date"], "2026-06-01")
        self.assertEqual(json.loads(event["after_json"])["reason_code"], "end_of_contract")

    def test_termination_blocked_by_scheduled_paternity_leave(self):
        self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_leave_conflict_hire",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {"person_id": "person_leave_conflict", "legal_name": "Leave Conflict"},
        }, role="admin")
        schedule = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_schedule_paternity",
            "op": "schedule_leave",
            "actor_id": "admin",
            "effective_from": "2026-03-01",
            "payload": {
                "person_id": "person_leave_conflict",
                "leave_type": "paternity/parental",
                "start_date": "2026-05-15",
                "end_date": "2026-07-15",
                "status": "scheduled",
            },
        }, role="admin")
        self.assertEqual(schedule["status"], "applied")

        result = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_leave_conflict_term",
            "op": "terminate_employee",
            "actor_id": "admin",
            "effective_from": "2026-06-01",
            "payload": {
                "person_id": "person_leave_conflict",
                "reason_code": "involuntary",
            },
        }, role="admin")

        self.assertEqual(result["status"], "rejected")
        self.assertEqual(
            result["error"]["code"],
            "scheduled_leave_conflict",
        )
        conflict = result["error"]["conflicts"][0]
        self.assertEqual(conflict["leave_type"], "paternity/parental")
        employment = self.db.execute(
            "SELECT status FROM employments "
            "WHERE tenant_id = 'tenant-a' AND person_id = 'person_leave_conflict' "
            "AND effective_to IS NULL"
        ).fetchone()
        self.assertEqual(employment["status"], "active")
        self.assertEqual(
            audit_log.get_by_operation(
                self.db, "tenant-a", "op_leave_conflict_term"
            ),
            [],
        )

    def test_termination_override_reason_is_logged_to_audit(self):
        self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_leave_override_hire",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {"person_id": "person_leave_override", "legal_name": "Leave Override"},
        }, role="admin")
        self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_leave_override_schedule",
            "op": "schedule_leave",
            "actor_id": "admin",
            "effective_from": "2026-03-01",
            "payload": {
                "person_id": "person_leave_override",
                "leave_type": "parental",
                "start_date": "2026-05-01",
                "end_date": "2026-06-30",
                "status": "active",
            },
        }, role="admin")
        result = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_leave_override_term",
            "op": "terminate_employee",
            "actor_id": "admin",
            "effective_from": "2026-05-15",
            "payload": {
                "person_id": "person_leave_override",
                "reason_code": "involuntary",
                "leave_conflict_override": True,
                "override_reason": "Approved exception after HR review",
            },
        }, role="admin")

        self.assertEqual(result["status"], "applied")
        event = audit_log.get_by_operation(
            self.db, "tenant-a", "op_leave_override_term"
        )[0]
        after = event["after"]
        self.assertEqual(
            after["leave_conflict_override"]["reason"],
            "Approved exception after HR review",
        )
        self.assertIn(
            "leave conflict overridden",
            event["detail"].lower(),
        )

    def test_scheduled_leave_does_not_cross_tenant_boundary(self):
        self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_leave_isolation_hire_a",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {"person_id": "person_leave_tenant_a", "legal_name": "Tenant A Leave"},
        }, role="admin")
        self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_leave_isolation_schedule",
            "op": "schedule_leave",
            "actor_id": "admin",
            "effective_from": "2026-03-01",
            "payload": {
                "person_id": "person_leave_tenant_a",
                "leave_type": "parental",
                "start_date": "2026-05-01",
                "end_date": "2026-07-01",
                "status": "scheduled",
            },
        }, role="admin")
        self._submit({
            "tenant_id": "tenant-b",
            "operation_id": "op_leave_isolation_hire_b",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {"person_id": "person_leave_tenant_b", "legal_name": "Tenant B Leave"},
        }, role="admin")
        result = self._submit({
            "tenant_id": "tenant-b",
            "operation_id": "op_leave_isolation_term_b",
            "op": "terminate_employee",
            "actor_id": "admin",
            "effective_from": "2026-06-01",
            "payload": {
                "person_id": "person_leave_tenant_b",
                "reason_code": "involuntary",
            },
        }, role="admin")

        self.assertEqual(result["status"], "applied")
        self.assertEqual(
            audit_log.get_by_operation(
                self.db, "tenant-a", "op_leave_isolation_term_b"
            ),
            [],
        )

    def test_termination_cannot_cross_tenant_boundary(self):
        self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_cross_tenant_term_hire",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {"person_id": "person_tenant_boundary", "legal_name": "Tenant A Person"},
        }, role="admin")
        result = self._submit({
            "tenant_id": "tenant-b",
            "operation_id": "op_cross_tenant_term",
            "op": "terminate_employee",
            "actor_id": "admin",
            "effective_from": "2026-06-01",
            "payload": {
                "person_id": "person_tenant_boundary",
                "reason_code": "involuntary",
            },
        }, role="admin")

        self.assertEqual(result["status"], "pending")
        employment = self.db.execute(
            """
            SELECT status FROM employments
            WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
            """,
            ("tenant-a", "person_tenant_boundary"),
        ).fetchone()
        self.assertEqual(employment["status"], "active")
        self.assertEqual(
            audit_log.get_by_operation(self.db, "tenant-b", "op_cross_tenant_term"),
            [],
        )

    def test_pay_change_applies_effective_dated_old_and_new_amounts(self):
        hire = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_pay_hire",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {
                "person_id": "person_pay_change",
                "legal_name": "Pay Change Person",
                "rate": "25.00",
                "pay_type": "hourly",
            },
        }, role="admin")
        self.assertEqual(hire["status"], "applied")

        result = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_pay_change",
            "op": "update_compensation",
            "actor_id": "admin",
            "effective_from": "2026-04-01",
            "payload": {
                "person_id": "person_pay_change",
                "pay_type": "hourly",
                "old_rate": "25.00",
                "rate": "30.00",
                "reason_code": "merit_increase",
            },
        }, role="admin")

        self.assertEqual(result["status"], "applied")
        rows = self.db.execute(
            """
            SELECT rate, effective_from, effective_to
            FROM compensations
            WHERE tenant_id = ? AND person_id = ?
            ORDER BY effective_from
            """,
            ("tenant-a", "person_pay_change"),
        ).fetchall()
        self.assertEqual(
            [(row["rate"], row["effective_from"], row["effective_to"]) for row in rows],
            [("25.00", "2026-01-01", "2026-04-01"), ("30.00", "2026-04-01", None)],
        )

    def test_pay_change_audit_records_tenant_reason_and_amounts(self):
        self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_pay_audit_hire",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {
                "person_id": "person_pay_audit",
                "legal_name": "Pay Audit Person",
                "rate": "78000.00",
                "pay_type": "salary",
            },
        }, role="admin")

        result = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_pay_audit",
            "op": "update_compensation",
            "actor_id": "admin",
            "effective_from": "2026-05-15",
            "payload": {
                "person_id": "person_pay_audit",
                "pay_type": "salary",
                "old_rate": "78000",
                "rate": "84000",
                "reason_code": "promotion",
            },
        }, role="admin")
        self.assertEqual(result["status"], "applied")

        event = self.db.execute(
            """
            SELECT tenant_id, effective_date, after_json
            FROM audit_events WHERE operation_id = ?
            """,
            ("op_pay_audit",),
        ).fetchone()
        self.assertEqual(event["tenant_id"], "tenant-a")
        self.assertEqual(event["effective_date"], "2026-05-15")
        after = json.loads(event["after_json"])
        self.assertEqual(
            (after["old_rate"], after["new_rate"], after["reason_code"]),
            ("78000.00", "84000.00", "promotion"),
        )

    def test_pay_change_cannot_cross_tenant_boundary(self):
        self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_cross_tenant_pay_hire",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {
                "person_id": "person_tenant_pay",
                "legal_name": "Tenant A Pay Person",
                "rate": "25.00",
                "pay_type": "hourly",
            },
        }, role="admin")

        result = self._submit({
            "tenant_id": "tenant-b",
            "operation_id": "op_cross_tenant_pay",
            "op": "update_compensation",
            "actor_id": "admin",
            "effective_from": "2026-06-01",
            "payload": {
                "person_id": "person_tenant_pay",
                "pay_type": "hourly",
                "old_rate": "25.00",
                "rate": "35.00",
                "reason_code": "merit_increase",
            },
        }, role="admin")

        self.assertEqual(result["status"], "pending")
        self.assertEqual(
            self.db.execute(
                """
                SELECT rate FROM compensations
                WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
                """,
                ("tenant-a", "person_tenant_pay"),
            ).fetchone()["rate"],
            "25.00",
        )
        self.assertEqual(
            audit_log.get_by_operation(self.db, "tenant-b", "op_cross_tenant_pay"),
            [],
        )

    def test_pay_change_requires_matching_jd_review(self):
        self._record_jd_review(tenant_id="tenant-a")
        hired = self._jd_hire(
            person_id="person_jd_pay_missing",
            operation_id="op_jd_pay_missing_hire",
        )
        self.assertEqual(hired["status"], "applied")

        with self.assertRaisesRegex(ValueError, "JD_REVIEW_REQUIRED"):
            self._submit({
                "tenant_id": "tenant-a",
                "operation_id": "op_jd_pay_missing",
                "op": "update_compensation",
                "actor_id": "admin",
                "effective_from": "2026-04-01",
                "payload": {
                    "person_id": "person_jd_pay_missing",
                    "jd_id": "jd-unreviewed",
                    "rate": "30.00",
                    "pay_type": "hourly",
                    "reason_code": "merit_increase",
                },
            }, role="admin")

    def test_pay_change_rejects_jd_review_older_than_365_days(self):
        stale_review_date = (date.today() - timedelta(days=366)).isoformat()
        self._record_jd_review(
            tenant_id="tenant-a",
            last_reviewed_at=stale_review_date,
        )
        hired = self._jd_hire(
            person_id="person_jd_pay_stale",
            operation_id="op_jd_pay_stale_hire",
        )
        self.assertEqual(hired["status"], "applied")

        with self.assertRaisesRegex(ValueError, "JD_REVIEW_REQUIRED"):
            self._submit({
                "tenant_id": "tenant-a",
                "operation_id": "op_jd_pay_stale",
                "op": "update_compensation",
                "actor_id": "admin",
                "effective_from": "2026-04-01",
                "payload": {
                    "person_id": "person_jd_pay_stale",
                    "jd_id": "jd-1",
                    "jd_version": 1,
                    "rate": "30.00",
                    "pay_type": "hourly",
                    "reason_code": "merit_increase",
                },
            }, role="admin")

    def test_pay_change_applies_with_fresh_active_jd_review(self):
        self._record_jd_review(tenant_id="tenant-a")
        hired = self._jd_hire(
            person_id="person_jd_pay_fresh",
            operation_id="op_jd_pay_fresh_hire",
        )
        self.assertEqual(hired["status"], "applied")
        updated = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_jd_pay_fresh",
            "op": "update_compensation",
            "actor_id": "admin",
            "effective_from": "2026-04-01",
            "payload": {
                "person_id": "person_jd_pay_fresh",
                "jd_id": "jd-1",
                "jd_version": 1,
                "rate": "30.00",
                "pay_type": "hourly",
                "reason_code": "merit_increase",
            },
        }, role="admin")
        self.assertEqual(updated["status"], "applied")

    def test_hire_requires_active_jd_review(self):
        self._record_jd_review(tenant_id="tenant-a", status="INACTIVE")
        with self.assertRaisesRegex(ValueError, "JD_REVIEW_REQUIRED"):
            self._jd_hire(
                person_id="person_jd_inactive",
                operation_id="op_jd_inactive_hire",
            )
        self.assertIsNone(self.db.execute(
            "SELECT 1 FROM persons WHERE person_id = 'person_jd_inactive'"
        ).fetchone())

    def test_hire_rejects_jd_level_mismatch(self):
        self._record_jd_review(tenant_id="tenant-a")
        with self.assertRaisesRegex(ValueError, "JD_LEVEL_MISMATCH"):
            self._jd_hire(
                person_id="person_jd_level_mismatch",
                operation_id="op_jd_level_mismatch",
                hire_level="L4",
            )

    def test_hire_requires_reviewed_promotion_backfill_source_event(self):
        self._record_jd_review(tenant_id="tenant-a", source_event=None)
        with self.assertRaisesRegex(ValueError, "JD_REVIEW_REQUIRED"):
            self._jd_hire(
                person_id="person_jd_backfill",
                operation_id="op_jd_backfill",
                promotion_backfill=True,
                source_event="promotion_backfill",
            )

        self._record_jd_review(
            tenant_id="tenant-a",
            source_event="promotion_backfill",
        )
        applied = self._jd_hire(
            person_id="person_jd_backfill",
            operation_id="op_jd_backfill",
            promotion_backfill=True,
            source_event="promotion_backfill",
        )
        self.assertEqual(applied["status"], "applied")

    def test_role_evolution_versions_without_mutating_baseline_jd(self):
        job_descriptions.setup(self.db)
        jd_id = job_descriptions.draft(
            self.db,
            {
                "job_title": "Analyst",
                "department": "Finance",
                "summary": "Baseline summary",
                "duties": "Baseline duties",
                "qualifications": "Baseline qualifications",
            },
            "jd_author",
        )
        self._record_jd_review(
            tenant_id="tenant-a",
            jd_id=str(jd_id),
            job_id=str(jd_id),
            role_name="Analyst",
            job_level="L2",
        )
        self._record_jd_review(
            tenant_id="tenant-a",
            jd_id=str(jd_id),
            job_id=str(jd_id),
            role_name="Analyst",
            job_level="L3",
            source_event="role_evolution",
        )

        evolution = self.db.execute(
            """
            SELECT version, job_level FROM role_evolution_versions
            WHERE tenant_id = 'tenant-a' AND role_key = 'role:Analyst'
            ORDER BY version
            """
        ).fetchall()
        self.assertEqual(
            [(row["version"], row["job_level"]) for row in evolution],
            [(1, "L2"), (2, "L3")],
        )
        baseline = self.db.execute(
            "SELECT version, summary, duties, qualifications, status "
            "FROM jd_versions WHERE job_id = ?",
            (jd_id,),
        ).fetchall()
        self.assertEqual(
            [tuple(row) for row in baseline],
            [(1, "Baseline summary", "Baseline duties", "Baseline qualifications", "Draft")],
        )

    def test_jd_override_is_audited_and_review_is_tenant_scoped(self):
        self._record_jd_review(tenant_id="tenant-a")
        with self.assertRaisesRegex(ValueError, "JD_REVIEW_REQUIRED"):
            self._jd_hire(
                person_id="person_jd_cross_tenant",
                operation_id="op_jd_cross_tenant",
                tenant_id="tenant-b",
            )

        applied = self._jd_hire(
            person_id="person_jd_cross_tenant",
            operation_id="op_jd_cross_tenant",
            tenant_id="tenant-b",
            jd_gate_override=True,
            override_reason="Emergency hire approved by HR leadership",
        )
        self.assertEqual(applied["status"], "applied")
        event = audit_log.get_by_operation(
            self.db, "tenant-b", "op_jd_cross_tenant"
        )[0]
        self.assertEqual(
            event["after"]["jd_gate"]["jd_gate_override"]["reason"],
            "Emergency hire approved by HR leadership",
        )
        self.assertEqual(
            audit_log.get_by_operation(
                self.db, "tenant-a", "op_jd_cross_tenant"
            ),
            [],
        )

    def test_canonical_mutations_are_tenant_scoped(self):
        hired = self._submit({
            "tenant_id": "tenant-a",
            "operation_id": "op_tenant_a_hire",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {"person_id": "person_tenant_a", "legal_name": "Tenant A"},
        }, role="admin")
        self.assertEqual(hired["status"], "applied")
        self.assertFalse(command_queue._person_exists(
            self.db, "tenant-b", "person_tenant_a"
        ))

        cross_tenant = self._submit({
            "tenant_id": "tenant-b",
            "operation_id": "op_tenant_b_update",
            "op": "update_work_location",
            "actor_id": "admin",
            "effective_from": "2026-03-01",
            "payload": {"person_id": "person_tenant_a", "state": "Ohio"},
        }, role="admin")
        self.assertEqual(cross_tenant["status"], "pending")
        self.assertEqual(command_queue.list_pending(self.db, "tenant-a"), [])
        pending_b = command_queue.list_pending(self.db, "tenant-b")
        self.assertEqual([row["tenant_id"] for row in pending_b], ["tenant-b"])
        self.assertEqual(
            audit_log.list_events(self.db, tenant_id="tenant-b"), []
        )

    # ------------------------------------------------------------------
    # 2. Idempotency
    # ------------------------------------------------------------------
    def test_idempotent_update_compensation(self):
        """Replaying the exact same operation_id only applies once."""
        # Hire first
        hire = self._submit({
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
                "reason_code": "merit_increase",
            },
        }

        first = self._submit(payload, role="admin")
        self.assertEqual(first["status"], "applied")

        second = self._submit(payload, role="admin")
        self.assertEqual(second["status"], "duplicate")

        # Only one open compensation version at the new rate
        rows = self.db.execute(
            "SELECT rate FROM compensations WHERE person_id=? AND effective_to IS NULL",
            (person_id,),
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["rate"], "30.00")

        # Only one audit event for that operation_id
        events = audit_log.get_by_operation(self.db, "demo-co", "op_raise_once")
        self.assertEqual(len(events), 1)

    # ------------------------------------------------------------------
    # 3. Effective-dated retroactivity
    # ------------------------------------------------------------------
    def test_effective_dated_historical_query(self):
        """Querying before and after a mid-period change returns different rates."""
        hire = self._submit({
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

        self._submit({
            "operation_id": "op_raise_hist",
            "op": "update_compensation",
            "actor_id": "admin",
            "effective_from": "2026-07-01",
            "payload": {
                "person_id": person_id,
                "rate": "28.00",
                "pay_type": "hourly",
                "reason_code": "merit_increase",
            },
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
        a = self._submit({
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
        b = self._submit({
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
            WHERE tenant_id = ? AND person_id = ? AND effective_to IS NULL
            """,
            (pid_b, "demo-co", pid_a),
        )

        # Now B reports to A would cycle
        with self.assertRaises(ValueError) as ctx:
            org_graph.validate_reports_to(self.db, "demo-co", pid_b, pid_a)
        self.assertIn("cycle", str(ctx.exception).lower())

        # Self-report also rejected
        with self.assertRaises(ValueError):
            org_graph.validate_reports_to(self.db, "demo-co", pid_a, pid_a)

    def test_set_reports_to_rejects_manager_cycle(self):
        hires = []
        for operation_id, name in [
            ("op_hire_cycle_a", "Cycle A"),
            ("op_hire_cycle_b", "Cycle B"),
        ]:
            hires.append(self._submit({
                "operation_id": operation_id,
                "op": "hire_employee",
                "actor_id": "admin",
                "effective_from": "2026-01-01",
                "payload": {"legal_name": name, "position_title": "Employee"},
            }, role="admin"))

        person_a = hires[0]["result"]["person_id"]
        person_b = hires[1]["result"]["person_id"]
        first_line = self._submit({
            "operation_id": "op_reports_a_to_b",
            "op": "set_reports_to",
            "actor_id": "admin",
            "effective_from": "2026-02-01",
            "payload": {
                "person_id": person_a,
                "reports_to_person_id": person_b,
            },
        }, role="admin")
        self.assertEqual(first_line["status"], "applied")

        cycle_command = command_from_dict({
            "operation_id": "op_reports_b_to_a",
            "op": "set_reports_to",
            "actor_id": "admin",
            "tenant_id": "demo-co",
            "effective_from": "2026-02-01",
            "payload": {
                "person_id": person_b,
                "reports_to_person_id": person_a,
            },
        })
        with self.assertRaisesRegex(ValueError, "reporting cycle"):
            mutations.apply_mutation(self.db, cycle_command)

    # ------------------------------------------------------------------
    # 5. Malformed / unauthorized rejection without corruption
    # ------------------------------------------------------------------
    def test_malformed_and_unauthorized_rejected(self):
        """Bad commands are rejected; DB state stays clean."""
        before_persons = self.db.execute("SELECT count(*) FROM persons").fetchone()[0]
        before_ops = self.db.execute("SELECT count(*) FROM applied_operations").fetchone()[0]

        # Missing op
        r1 = self._submit({
            "operation_id": "op_bad_1",
            "actor_id": "admin",
            "payload": {},
        }, role="admin")
        self.assertEqual(r1["status"], "rejected")

        # Unknown op
        r2 = self._submit({
            "operation_id": "op_bad_2",
            "op": "delete_everything",
            "actor_id": "admin",
            "payload": {},
        }, role="admin")
        self.assertEqual(r2["status"], "rejected")

        missing_tenant = command_queue.submit(self.db, {
            "operation_id": "op_bad_tenant",
            "op": "hire_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {"legal_name": "No Tenant"},
        }, role="admin")
        self.assertEqual(missing_tenant["status"], "rejected")
        self.assertIn("tenant_id", missing_tenant["error"])

        # Unauthorized role
        r3 = self._submit({
            "operation_id": "op_bad_3",
            "op": "hire_employee",
            "actor_id": "someone",
            "effective_from": "2026-01-01",
            "payload": {"legal_name": "Should Fail"},
        }, role="approver")  # approver cannot hire
        self.assertEqual(r3["status"], "rejected")
        self.assertIn("not allowed", r3["error"].lower())

        # Terminate non-existent person → pending (not corruption)
        r4 = self._submit({
            "operation_id": "op_bad_4",
            "op": "terminate_employee",
            "actor_id": "admin",
            "effective_from": "2026-01-01",
            "payload": {
                "person_id": "person_does_not_exist",
                "reason_code": "voluntary_resignation",
            },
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
        hire = self._submit({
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
        report = reconciliation.run_reconciliation(self.db, "demo-co")
        self.assertIn("summary", report)
        self.assertIn("total_issues", report["summary"])


if __name__ == "__main__":
    unittest.main()
