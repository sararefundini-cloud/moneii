"""Regression tests for bugs found in the Version 2 debugging pass."""
import json, os, sys, tempfile, threading, unittest, http.client
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app, benefits
from http.server import ThreadingHTTPServer


class CalcFixes(unittest.TestCase):
    hourly = {'pay_type': 'hourly', 'rate': '25', 'termination_date': None}
    salary = {'pay_type': 'salary', 'rate': '78000', 'termination_date': None}

    def test_non_numeric_hours_is_value_error(self):
        for bad in ('abc', True, '1,5', ''):
            with self.assertRaises(ValueError):
                app.calculate(self.hourly, '2026-01-01', '2026-01-07', bad, 0)

    def test_multi_week_overtime_is_flagged(self):
        r = app.calculate(self.hourly, '2026-03-01', '2026-03-14', 80, 0)
        self.assertEqual(r['status'], 'Review required')
        self.assertIn('ONE workweek', r['flags'][0])

    def test_single_week_overtime_not_flagged(self):
        self.assertEqual(app.calculate(self.hourly, '2026-03-01', '2026-03-07', 45, 0)['flags'], [])

    def test_salary_wrong_period_flagged(self):
        self.assertEqual(app.calculate(self.salary, '2026-03-01', '2026-03-01', 0, 0)['status'], 'Review required')
        self.assertEqual(app.calculate(self.salary, '2026-03-01', '2026-03-14', 0, 0)['flags'], [])


class BenefitFixes(unittest.TestCase):
    def setUp(self):
        import sqlite3
        self.db = sqlite3.connect(':memory:'); self.db.row_factory = sqlite3.Row
        benefits.setup(self.db)
        self.cid = benefits.create(self.db, dict(employee_ref='E1', reason='Other', explanation='x', plan_name='p', requested_action='a'))

    def move(self, status):
        return benefits.transition(self.db, dict(id=self.cid, status=status, reviewer='r', rationale='r', authority='Plan doc §4', evidence_reference='EV-1'))

    def test_cannot_reopen_closed_case(self):
        self.move('Approved'); self.move('Appealed')
        with self.assertRaises(ValueError): self.move('Open')

    def test_cannot_appeal_open_case(self):
        with self.assertRaises(ValueError): self.move('Appealed')

    def test_closed_case_only_moves_to_appealed(self):
        self.move('Denied')
        with self.assertRaises(ValueError): self.move('Approved')
        self.move('Appealed'); self.move('Approved')   # appeal outcome is allowed


class HttpHardening(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        app.DB = Path(cls.tmp.name) / 't.db'
        cls.creds = app.init_db()
        cls.srv = ThreadingHTTPServer(('127.0.0.1', 8765), app.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        from authhelper import login
        cls.cookie = login('pat', cls.creds['pat'])

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close(); cls.tmp.cleanup()

    def post(self, path, body, headers=None, host='127.0.0.1:8765'):
        c = http.client.HTTPConnection('127.0.0.1', 8765, timeout=3)
        h = {'Content-Type': 'application/json', 'Host': host, 'Cookie': self.cookie}; h.update(headers or {})
        c.request('POST', path, body if isinstance(body, str) else json.dumps(body), h)
        r = c.getresponse(); return r.status, r.read()

    def test_bad_hours_returns_400_not_a_dropped_connection(self):
        st, _ = self.post('/api/payroll/simulate', dict(employee_id='DEMO-003', period_start='2026-03-01', period_end='2026-03-07', hours='abc', deductions=0))
        self.assertEqual(st, 400)

    def test_non_string_employee_id_returns_400(self):
        st, _ = self.post('/api/payroll/simulate', dict(employee_id=['x'], period_start='2026-03-01', period_end='2026-03-07', hours=1))
        self.assertEqual(st, 400)

    def test_negative_content_length_does_not_hang(self):
        st, _ = self.post('/api/findings/update', '{}', {'Content-Length': '-1'})
        self.assertEqual(st, 400)

    def test_text_plain_post_rejected(self):
        st, _ = self.post('/api/findings/update', '{"id":1,"status":"Dismissed"}', {'Content-Type': 'text/plain'})
        self.assertEqual(st, 400)

    def test_foreign_origin_rejected(self):
        st, _ = self.post('/api/findings/update', dict(id=1, status='Open'), {'Origin': 'https://evil.example'})
        self.assertEqual(st, 403)

    def test_foreign_host_rejected(self):
        st, _ = self.post('/api/findings/update', dict(id=1, status='Open'), host='evil.example')
        self.assertEqual(st, 403)

    def test_same_origin_still_works(self):
        st, _ = self.post('/api/findings/update', dict(id=1, status='Investigating', note='ok'), {'Origin': 'http://127.0.0.1:8765'})
        self.assertEqual(st, 200)


if __name__ == '__main__': unittest.main()
