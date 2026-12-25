import sqlite3, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import workflow as w

class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.db = db = sqlite3.connect(':memory:'); db.row_factory = sqlite3.Row
        db.executescript('''CREATE TABLE employees(id TEXT PRIMARY KEY,name TEXT,pay_type TEXT,rate TEXT,termination_date TEXT);
        CREATE TABLE events(id INTEGER PRIMARY KEY,at TEXT,action TEXT,entity TEXT,detail TEXT);''')
        db.executemany('INSERT INTO employees VALUES(?,?,?,?,?)', [('D1', 'Alex Example', 'hourly', '25', '2026-03-14'), ('D2', 'Jordan Sample', 'salary', '78000', None)])
        w.setup(db)
    def make(self, text, who='Pat', reason_code=None):
        data = {'text': text, 'requester': who}
        if reason_code is not None: data['reason_code'] = reason_code
        return w.create(self.db, data)
    def state(self, eid='D2'): return [e for e in w.employees(self.db) if e['id'] == eid][0]

    def test_termination_with_leave_on_record_is_flagged(self):
        self.make('Jordan Sample paternity leave starts 2026-05-02')
        self.make('Jordan Sample terminated 2026-05-01', reason_code='voluntary_resignation')
        self.assertIn('LEGAL REVIEW', w.list_requests(self.db)[0]['tasks'][2]['title'])
    def test_termination_without_leave_is_not_flagged(self):
        self.make('Jordan Sample terminated 2026-05-01', reason_code='voluntary_resignation')
        self.assertNotIn('LEGAL REVIEW', w.list_requests(self.db)[0]['tasks'][0]['title'])
    def test_termination_blocked_until_two_different_people_sign_off(self):
        r = self.make('Jordan Sample terminated 2026-05-01', reason_code='voluntary_resignation')
        ok = {'id': r['id'], 'decision': 'approve', 'approver': 'Sam'}
        with self.assertRaises(ValueError): w.decide(self.db, ok)
        a, b = [t['id'] for t in w.list_requests(self.db)[0]['tasks'][:2]]
        with self.assertRaises(ValueError): w.complete_task(self.db, {'id': a}, 'Pat')
        w.complete_task(self.db, {'id': a}, 'admin')
        with self.assertRaises(ValueError): w.complete_task(self.db, {'id': b}, 'admin')
        w.complete_task(self.db, {'id': b}, 'sam')
        w.decide(self.db, ok)
        self.assertEqual(self.state()['termination_date'], '2026-05-01')
    def test_relocation_proposes_tasks_but_changes_nothing(self):
        r = self.make('Jordan Sample moved to Ohio')
        self.assertEqual(r['status'], 'Pending approval')
        self.assertEqual(len(w.list_requests(self.db)[0]['tasks']), 4)
        self.assertEqual(self.state()['work_state'], 'Indiana')
    def test_approval_applies_change_and_audits(self):
        r = self.make('Jordan Sample relocated to Ohio effective 2026-04-01')
        w.decide(self.db, {'id': r['id'], 'decision': 'approve', 'approver': 'Sam'})
        self.assertEqual(self.state()['work_state'], 'Ohio')
        self.assertTrue(self.db.execute("SELECT 1 FROM events WHERE action='request_approved'").fetchone())
    def test_self_approval_blocked(self):
        r = self.make('Jordan Sample moved to Ohio')
        with self.assertRaises(ValueError): w.decide(self.db, {'id': r['id'], 'decision': 'approve', 'approver': ' pat '})
        self.assertEqual(self.state()['work_state'], 'Indiana')
    def test_unknown_employee_needs_clarification_without_tasks(self):
        r = self.make('John Smith moved to Ohio')
        self.assertEqual(r['status'], 'Needs clarification')
        self.assertEqual(w.list_requests(self.db)[0]['tasks'], [])
    def test_gibberish_is_not_pretended_to_be_understood(self):
        self.assertEqual(self.make('asdf')['status'], 'Needs clarification')
    def test_termination_needs_date_then_applies(self):
        self.assertEqual(self.make('Jordan Sample resigned', reason_code='voluntary_resignation')['status'], 'Needs clarification')
        r = self.make('Jordan Sample resigned, last day 2026-05-01', reason_code='voluntary_resignation')
        for t, who in zip(w.list_requests(self.db)[0]['tasks'][:2], ('admin', 'sam')): w.complete_task(self.db, {'id': t['id']}, who)
        w.decide(self.db, {'id': r['id'], 'decision': 'approve', 'approver': 'Sam'})
        self.assertEqual(self.state()['termination_date'], '2026-05-01')
    def test_reject_cancels_tasks_and_changes_nothing(self):
        r = self.make('Jordan Sample moved to Ohio')
        w.decide(self.db, {'id': r['id'], 'decision': 'reject', 'approver': 'Sam'})
        self.assertTrue(all(t['status'] == 'Cancelled' for t in w.list_requests(self.db)[0]['tasks']))
        self.assertEqual(self.state()['work_state'], 'Indiana')
        with self.assertRaises(ValueError): w.decide(self.db, {'id': r['id'], 'decision': 'approve', 'approver': 'Sam'})
    def test_tasks_only_after_approval(self):
        r = self.make('Jordan Sample moved to Ohio'); tid = w.list_requests(self.db)[0]['tasks'][0]['id']
        with self.assertRaises(ValueError): w.complete_task(self.db, {'id': tid})
        w.decide(self.db, {'id': r['id'], 'decision': 'approve', 'approver': 'Sam'}); w.complete_task(self.db, {'id': tid})
    def test_west_virginia_is_not_virginia(self):
        self.make('Jordan Sample moved to West Virginia')
        w.decide(self.db, {'id': 1, 'decision': 'approve', 'approver': 'Sam'})
        self.assertEqual(self.state()['work_state'], 'West Virginia')
    def test_same_state_and_already_terminated_flagged(self):
        self.assertEqual(self.make('Jordan Sample moved to Indiana')['status'], 'Needs clarification')
        self.assertEqual(self.make('Alex Example resigned 2026-06-01', reason_code='voluntary_resignation')['status'], 'Needs clarification')

    def test_termination_requires_reason_code(self):
        r = self.make('Jordan Sample resigned effective 2026-05-01')
        self.assertEqual(r['status'], 'Needs clarification')
        self.assertEqual(w.list_requests(self.db)[0]['tasks'], [])

    def test_pay_change_requires_date_amounts_and_reason_code(self):
        self.assertEqual(
            self.make('Jordan Sample pay changed from $78,000 to $84,000')['status'],
            'Needs clarification',
        )
        request = self.make(
            'Jordan Sample pay changed from $78,000 to $84,000 effective 2026-05-01',
            reason_code='promotion',
        )
        self.assertEqual(request['status'], 'Pending approval')
        w.decide(
            self.db,
            {'id': request['id'], 'decision': 'approve', 'approver': 'Sam'},
        )
        self.assertEqual(self.state()['rate'], '84000.00')

    def test_hire_request_requires_effective_date_and_reason_code(self):
        missing = self.make('Hire Avery Example')
        self.assertEqual(missing['status'], 'Needs clarification')
        self.assertEqual(w.list_requests(self.db)[0]['tasks'], [])
        ready = self.make(
            'Hire Avery Example effective 2026-05-01',
            reason_code='new_hire',
        )
        self.assertEqual(ready['status'], 'Pending approval')
        self.assertEqual(w.list_requests(self.db)[0]['kind'], 'hire')

    def test_hire_request_rejects_existing_employee_name(self):
        request = self.make(
            'Hire Jordan Sample effective 2026-05-01',
            reason_code='new_hire',
        )
        self.assertEqual(request['status'], 'Needs clarification')

if __name__ == '__main__': unittest.main()
