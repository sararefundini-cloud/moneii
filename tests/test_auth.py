import sqlite3, sys, tempfile, threading, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app, auth, workflow
from http.server import ThreadingHTTPServer
from authhelper import call, login

class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(); app.DB = Path(cls.tmp.name) / 'a.db'
        cls.creds = app.init_db()
        cls.srv = ThreadingHTTPServer(('127.0.0.1', 8765), app.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close(); cls.tmp.cleanup()
    def setUp(self): auth.FAILS.clear()
    def as_(self, u): return login(u, self.creds[u])
    REQ = {'text': 'Jordan Sample moved to Ohio'}

    def test_api_requires_login_but_static_files_do_not(self):
        for m, p in (('GET', '/api/findings'), ('GET', '/api/employees'), ('POST', '/api/requests/create')):
            self.assertEqual(call(m, p, {} if m == 'POST' else None)[0], 401)
        self.assertEqual(call('GET', '/')[0], 200)
    def test_bad_credentials_give_identical_errors(self):
        a = call('POST', '/api/login', {'username': 'pat', 'password': 'wrong'})
        b = call('POST', '/api/login', {'username': 'nobody', 'password': 'wrong'})
        self.assertEqual((a[0], a[2]), (401, b[2])); self.assertEqual(b[0], 401)
    def test_cookie_flags_and_no_plaintext_passwords(self):
        st, cookie, _ = call('POST', '/api/login', {'username': 'pat', 'password': self.creds['pat']})
        self.assertIn('HttpOnly', cookie); self.assertIn('SameSite=Strict', cookie)
        stored = sqlite3.connect(app.DB).execute('SELECT pw FROM users').fetchall()
        self.assertTrue(all('$' in r[0] and self.creds['pat'] not in r[0] for r in stored))
    def test_roles_enforced(self):
        self.assertEqual(call('POST', '/api/requests/decide', {'id': 1, 'decision': 'approve'}, self.as_('pat'))[0], 403)
        self.assertEqual(call('POST', '/api/requests/create', self.REQ, self.as_('sam'))[0], 403)
    def test_identity_comes_from_session_not_client(self):
        pat = self.as_('pat')
        call('POST', '/api/requests/create', {**self.REQ, 'requester': 'somebody-else'}, pat)
        reqs = call('GET', '/api/requests', None, pat)[2]['requests']
        self.assertEqual(reqs[0]['requester'], 'pat')
    def test_requester_cannot_approve_own_but_another_user_can(self):
        admin, sam = self.as_('admin'), self.as_('sam')
        rid = call('POST', '/api/requests/create', self.REQ, admin)[2]['id']
        self.assertEqual(call('POST', '/api/requests/decide', {'id': rid, 'decision': 'approve', 'approver': 'sam'}, admin)[0], 400)
        self.assertEqual(call('POST', '/api/requests/decide', {'id': rid, 'decision': 'approve'}, sam)[0], 200)
        done = [r for r in call('GET', '/api/requests', None, sam)[2]['requests'] if r['id'] == rid][0]
        self.assertEqual(done['decided_by'], 'sam')
        db = sqlite3.connect(app.DB)
        db.row_factory = sqlite3.Row
        state = {e["name"]: e["work_state"] for e in workflow.employees(db)}
        self.assertEqual(state["Jordan Sample"], "Ohio")
        self.assertTrue(db.execute("SELECT 1 FROM events WHERE action='request_approved'").fetchone())
        db.close()
    def test_history_exception_and_performance_pages_load(self):
        admin = self.as_('admin')
        for p in ('/api/hr/history', '/api/exceptions', '/api/exceptions/events', '/api/performance/records'):
            self.assertEqual(call('GET', p, None, admin)[0], 200)
    def test_save_buttons_reach_the_server(self):
        admin = self.as_('admin')
        body = {'kind': 'Payroll', 'source_ref': 'T-1', 'description': 'Test'}
        self.assertEqual(call('POST', '/api/exceptions/create', body, admin)[0], 200)
        job = {'job_title': 'Analyst', 'department': 'HR', 'summary': 's', 'duties': 'd', 'qualifications': 'q'}
        self.assertEqual(call('POST', '/api/jd/create', job, admin)[0], 200)

    def test_logout_invalidates_session(self):
        c = self.as_('pat'); self.assertEqual(call('GET', '/api/me', None, c)[0], 200)
        call('POST', '/api/logout', {}, c); self.assertEqual(call('GET', '/api/me', None, c)[0], 401)
    def test_lockout_after_repeated_failures(self):
        for _ in range(5): call('POST', '/api/login', {'username': 'sam', 'password': 'bad'})
        self.assertEqual(call('POST', '/api/login', {'username': 'sam', 'password': self.creds['sam']})[0], 429)

if __name__ == '__main__': unittest.main()
