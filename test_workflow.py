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
    def make(self, text, who='Pat'): return w.create(self.db, {'text': text, 'requester': who})
    def state(self, eid='D2'): return [e for e in w.employees(self.db) if e['id'] == eid][0]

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
        self.assertEqual(self.make('Jordan Sample resigned')['status'], 'Needs clarification')
        r = self.make('Jordan Sample resigned, last day 2026-05-01')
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
        self.assertEqual(self.make('Alex Example resigned 2026-06-01')['status'], 'Needs clarification')

if __name__ == '__main__': unittest.main()
