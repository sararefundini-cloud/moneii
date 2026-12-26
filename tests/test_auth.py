import csv, io, ipaddress, json, sqlite3, sys, tempfile, threading, unittest
from pathlib import Path
from unittest.mock import patch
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
    def test_tls_headers_require_https_or_a_trusted_proxy(self):
        headers = {'X-Forwarded-Proto': 'https'}
        with patch.object(app, 'HTTPS_ENABLED', False), patch.object(app, 'TRUSTED_PROXIES', ()):
            status, response_headers, _ = call(
                'POST', '/api/login',
                {'username': 'pat', 'password': self.creds['pat']},
                headers=headers, include_headers=True,
            )
        self.assertEqual(status, 200)
        self.assertNotIn('Secure', response_headers['Set-Cookie'])
        self.assertNotIn('Strict-Transport-Security', response_headers)

        with patch.object(app, 'HTTPS_ENABLED', False), patch.object(
            app, 'TRUSTED_PROXIES', (ipaddress.ip_network('127.0.0.1/32'),)
        ):
            status, response_headers, _ = call(
                'POST', '/api/login',
                {'username': 'pat', 'password': self.creds['pat']},
                headers=headers, include_headers=True,
            )
        self.assertEqual(status, 200)
        self.assertIn('Secure', response_headers['Set-Cookie'])
        self.assertEqual(
            response_headers['Strict-Transport-Security'],
            'max-age=31536000; includeSubDomains',
        )

    def test_existing_auth_tables_migrate_and_bind_session_tenant(self):
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        db.executescript('''
            CREATE TABLE users(username TEXT PRIMARY KEY, display TEXT NOT NULL,
                               role TEXT NOT NULL, pw TEXT NOT NULL);
            CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, username TEXT NOT NULL,
                                  expires REAL NOT NULL);
        ''')
        token = 'legacy-session-token'
        db.execute(
            'INSERT INTO users VALUES(?,?,?,?)',
            ('legacy', 'Legacy User', 'admin', auth.hash_pw('password')),
        )
        db.execute(
            'INSERT INTO sessions VALUES(?,?,?)',
            (auth._sha(token), 'legacy', 9999999999),
        )

        auth.setup(db)

        self.assertEqual(auth.user_for(db, token)['tenant_id'], 'demo-co')
        db.execute("UPDATE users SET tenant_id = 'tenant-other' WHERE username = 'legacy'")
        self.assertIsNone(auth.user_for(db, token))
        db.close()
    def test_roles_enforced(self):
        self.assertEqual(call('POST', '/api/requests/decide', {'id': 1, 'decision': 'approve'}, self.as_('pat'))[0], 403)
        self.assertEqual(call('POST', '/api/requests/create', self.REQ, self.as_('sam'))[0], 403)
    def test_identity_comes_from_session_not_client(self):
        pat = self.as_('pat')
        call('POST', '/api/requests/create', {**self.REQ, 'requester': 'somebody-else'}, pat)
        reqs = call('GET', '/api/requests', None, pat)[2]['requests']
        self.assertEqual(reqs[0]['requester'], 'pat')
    def test_canonical_mutation_tenant_comes_from_session(self):
        with app.session() as db:
            db.execute("UPDATE users SET tenant_id = 'tenant-pat' WHERE username = 'pat'")
        try:
            status, cookie, user = call(
                'POST', '/api/login',
                {'username': 'pat', 'password': self.creds['pat']},
            )
            self.assertEqual(status, 200)
            self.assertEqual(user['tenant_id'], 'tenant-pat')

            operation_id = 'op_session_tenant_test'
            status, _, outcome = call('POST', '/api/mutations', {
                'operation_id': operation_id,
                'op': 'hire_employee',
                'actor_id': 'forged-actor',
                'tenant_id': 'forged-tenant',
                'effective_from': '2026-01-01',
                'payload': {
                    'person_id': 'person_session_tenant_test',
                    'legal_name': 'Session Tenant',
                },
            }, cookie.split(';')[0])
            self.assertEqual(status, 200)
            self.assertEqual(outcome['status'], 'applied')

            with app.session() as db:
                person = db.execute(
                    "SELECT tenant_id FROM persons WHERE person_id = ?",
                    ('person_session_tenant_test',),
                ).fetchone()
                event = db.execute(
                    "SELECT tenant_id, actor_id FROM audit_events WHERE operation_id = ?",
                    (operation_id,),
                ).fetchone()
            self.assertEqual(person['tenant_id'], 'tenant-pat')
            self.assertEqual(event['tenant_id'], 'tenant-pat')
            self.assertEqual(event['actor_id'], 'pat')

            other_tenant_events = call(
                'GET', '/api/mutations/audit', None, self.as_('sam')
            )[2]
            self.assertFalse(any(row['operation_id'] == operation_id for row in other_tenant_events))
        finally:
            with app.session() as db:
                db.execute("UPDATE users SET tenant_id = 'demo-co' WHERE username = 'pat'")
    def test_audit_export_is_strictly_scoped_to_session_tenant(self):
        with app.session() as db:
            db.execute("UPDATE users SET tenant_id = 'tenant-a' WHERE username = 'pat'")
            db.execute("UPDATE users SET tenant_id = 'tenant-b' WHERE username = 'sam'")
            for tenant_id, operation_id, event_id, detail in (
                ('tenant-a', 'op_export_tenant_a', 'evt_export_tenant_a', 'Tenant A only event'),
                ('tenant-b', 'op_export_tenant_b', 'evt_export_tenant_b', 'Tenant B secret event'),
            ):
                db.execute(
                    '''
                    INSERT INTO applied_operations
                        (operation_id, tenant_id, applied_at, op, actor_id)
                    VALUES (?, ?, ?, ?, ?)
                    ''',
                    (operation_id, tenant_id, '2026-12-25T00:00:00+00:00', 'test_export', 'tester'),
                )
                db.execute(
                    '''
                    INSERT INTO audit_events
                        (event_id, operation_id, tenant_id, op, actor_id,
                         entity_type, entity_id, effective_date, recorded_at,
                         schema_version, detail)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    (
                        event_id, operation_id, tenant_id, 'test_export', 'tester',
                        'test', event_id, '2026-12-25', '2026-12-25T00:00:00+00:00',
                        '1', detail,
                    ),
                )
        try:
            pat = self.as_('pat')
            status, headers, body = call(
                'GET', '/api/audit/export', None, pat, include_headers=True,
            )
            self.assertEqual(status, 200)
            self.assertEqual(headers['Content-Type'], 'text/csv; charset=utf-8')
            self.assertIn('attachment', headers['Content-Disposition'])

            csv_text = body.decode('utf-8')
            rows = list(csv.DictReader(io.StringIO(csv_text)))
            self.assertTrue(rows)
            self.assertTrue(all(row['tenant_id'] == 'tenant-a' for row in rows))
            self.assertTrue(any(row['detail'] == 'Tenant A only event' for row in rows))
            self.assertFalse(any(row['detail'] == 'Tenant B secret event' for row in rows))
            self.assertNotIn('Tenant B secret event', csv_text)
        finally:
            with app.session() as db:
                db.execute("UPDATE users SET tenant_id = 'demo-co' WHERE username = 'pat'")
                db.execute("UPDATE users SET tenant_id = 'demo-co' WHERE username = 'sam'")
    def _audit_import_row(self, *, event_id, operation_id, tenant_id, detail):
        return {
            'event_id': event_id,
            'operation_id': operation_id,
            'tenant_id': tenant_id,
            'op': 'employee_import',
            'actor_id': 'importer',
            'entity_type': 'employee',
            'entity_id': f'employee-{event_id}',
            'effective_date': '2026-12-25',
            'recorded_at': '2026-12-25T00:00:00+00:00',
            'schema_version': '1',
            'before_json': '',
            'after_json': '{"name":"Imported Employee"}',
            'detail': detail,
        }

    def _audit_import_csv(self, *rows):
        output = io.StringIO(newline='')
        writer = csv.DictWriter(output, fieldnames=app.AUDIT_CSV_COLUMNS, lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
        return output.getvalue()

    def test_audit_import_accepts_rows_for_session_tenant(self):
        with app.session() as db:
            db.execute("UPDATE users SET tenant_id = 'tenant-a' WHERE username = 'pat'")
        try:
            cookie = self.as_('pat')
            csv_payload = self._audit_import_csv(self._audit_import_row(
                event_id='evt_import_tenant_a',
                operation_id='op_import_tenant_a',
                tenant_id='tenant-a',
                detail='Imported employee audit event',
            ))
            status, _, response = call(
                'POST', '/api/audit/import', csv_payload, cookie,
                headers={'Content-Type': 'text/csv'}, include_headers=True,
            )
            self.assertEqual(status, 201)
            self.assertEqual(response, {'imported': 1})
            with app.session() as db:
                event = db.execute(
                    'SELECT tenant_id, entity_type, detail FROM audit_events WHERE event_id = ?',
                    ('evt_import_tenant_a',),
                ).fetchone()
            self.assertEqual(
                tuple(event), ('tenant-a', 'employee', 'Imported employee audit event'),
            )
        finally:
            with app.session() as db:
                db.execute("UPDATE users SET tenant_id = 'demo-co' WHERE username = 'pat'")

    def test_audit_import_rejects_cross_tenant_rows_atomically(self):
        with app.session() as db:
            db.execute("UPDATE users SET tenant_id = 'tenant-a' WHERE username = 'pat'")
        try:
            cookie = self.as_('pat')
            csv_payload = self._audit_import_csv(
                self._audit_import_row(
                    event_id='evt_import_valid_before_mismatch',
                    operation_id='op_import_valid_before_mismatch',
                    tenant_id='tenant-a',
                    detail='Must not be imported',
                ),
                self._audit_import_row(
                    event_id='evt_import_tenant_b',
                    operation_id='op_import_tenant_b',
                    tenant_id='tenant-b',
                    detail='Cross-tenant row',
                ),
            )
            status, _, response = call(
                'POST', '/api/audit/import', csv_payload, cookie,
                headers={'Content-Type': 'text/csv'}, include_headers=True,
            )
            self.assertEqual(status, 400)
            self.assertIn('tenant_id', response['error'])
            with app.session() as db:
                imported = db.execute(
                    '''
                    SELECT count(*) FROM audit_events
                    WHERE event_id IN (?, ?)
                    ''',
                    ('evt_import_valid_before_mismatch', 'evt_import_tenant_b'),
                ).fetchone()[0]
                operations = db.execute(
                    '''
                    SELECT count(*) FROM applied_operations
                    WHERE operation_id IN (?, ?)
                    ''',
                    ('op_import_valid_before_mismatch', 'op_import_tenant_b'),
                ).fetchone()[0]
            self.assertEqual(imported, 0)
            self.assertEqual(operations, 0)
        finally:
            with app.session() as db:
                db.execute("UPDATE users SET tenant_id = 'demo-co' WHERE username = 'pat'")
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
    def test_approved_move_shows_in_tenant_activity(self):
        pat, sam = self.as_('pat'), self.as_('sam')
        rid = call(
            'POST',
            '/api/requests/create',
            {
                'text': 'Taylor Test moved to Ohio effective 2026-04-01',
                'requester': 'pat',
            },
            pat,
        )[2]['id']
        self.assertEqual(call('GET', '/api/activity', None, sam)[2], [])
        self.assertEqual(
            call(
                'POST',
                '/api/requests/decide',
                {'id': rid, 'decision': 'approve'},
                sam,
            )[0],
            200,
        )
        rows = call('GET', '/api/activity', None, sam)[2]
        self.assertTrue(rows)
        self.assertEqual(
            (rows[0]['before'], rows[0]['after'], rows[0]['by']),
            ('Indiana', 'Ohio', 'sam'),
        )
        with app.session() as db:
            db.execute("UPDATE users SET tenant_id = 'tenant-other' WHERE username = 'sam'")
        try:
            other_tenant_session = self.as_('sam')
            self.assertEqual(
                call('GET', '/api/activity', None, other_tenant_session)[2], [],
            )
        finally:
            with app.session() as db:
                db.execute("UPDATE users SET tenant_id = 'demo-co' WHERE username = 'sam'")
    def test_approved_termination_uses_canonical_mutation_and_audit(self):
        pat, sam, admin = self.as_('pat'), self.as_('sam'), self.as_('admin')
        status, _, created = call(
            'POST',
            '/api/requests/create',
            {
                'text': 'Taylor Test resigned effective 2026-04-15',
                'reason_code': 'voluntary_resignation',
            },
            pat,
        )
        self.assertEqual(status, 201)
        requests = call('GET', '/api/requests', None, pat)[2]['requests']
        request = next(row for row in requests if row['id'] == created['id'])
        signoffs = [task for task in request['tasks'] if task['title'].startswith('SIGN-OFF')]
        self.assertEqual(len(signoffs), 2)
        self.assertEqual(
            call('POST', '/api/requests/task', {'id': signoffs[0]['id']}, admin)[0],
            200,
        )
        self.assertEqual(
            call('POST', '/api/requests/task', {'id': signoffs[1]['id']}, sam)[0],
            200,
        )
        self.assertEqual(
            call(
                'POST',
                '/api/requests/decide',
                {'id': created['id'], 'decision': 'approve'},
                sam,
            )[0],
            200,
        )

        with app.session() as db:
            event = db.execute(
                """
                SELECT tenant_id, effective_date, after_json
                FROM audit_events
                WHERE tenant_id = 'demo-co' AND op = 'terminate_employee'
                  AND effective_date = '2026-04-15'
                """
            ).fetchone()
            self.assertIsNotNone(event)
            self.assertEqual(
                json.loads(event['after_json'])['reason_code'],
                'voluntary_resignation',
            )
            employment = db.execute(
                """
                SELECT status, termination_date, termination_reason_code
                FROM employments
                WHERE tenant_id = 'demo-co' AND status = 'terminated'
                  AND termination_date = '2026-04-15'
                """
            ).fetchone()
            self.assertIsNotNone(employment)
            self.assertEqual(
                (employment['status'], employment['termination_reason_code']),
                ('terminated', 'voluntary_resignation'),
            )
    def test_approved_pay_change_uses_canonical_mutation_and_audit(self):
        pat, sam = self.as_('pat'), self.as_('sam')
        status, _, created = call(
            'POST',
            '/api/requests/create',
            {
                'text': 'Taylor Test pay changed from $21.50 to $24.00 effective 2026-04-15',
                'reason_code': 'merit_increase',
            },
            pat,
        )
        self.assertEqual(status, 201)
        admin = self.as_('admin')
        job = {'job_title': 'Specialist', 'department': 'HR', 'summary': 's', 'duties': 'd', 'qualifications': 'q'}
        job_id = call('POST', '/api/jd/create', job, pat)[2]['id']
        self.assertEqual(call('POST', '/api/jd/approve', {'id': job_id}, admin)[0], 200)
        review = {'id': created['id'], 'job_id': job_id}
        self.assertEqual(call('POST', '/api/requests/jd-review', review, sam)[0], 200)
        self.assertEqual(
            call(
                'POST',
                '/api/requests/decide',
                {'id': created['id'], 'decision': 'approve'},
                sam,
            )[0],
            200,
        )

        with app.session() as db:
            event = db.execute(
                """
                SELECT tenant_id, effective_date, after_json
                FROM audit_events
                WHERE tenant_id = 'demo-co' AND op = 'update_compensation'
                  AND effective_date = '2026-04-15'
                """
            ).fetchone()
            self.assertIsNotNone(event)
            after = json.loads(event['after_json'])
            self.assertEqual(
                (after['old_rate'], after['new_rate'], after['reason_code']),
                ('21.50', '24.00', 'merit_increase'),
            )
            employee = db.execute(
                "SELECT rate FROM employees WHERE id = 'DEMO-003'"
            ).fetchone()
            self.assertEqual(employee['rate'], '24.00')
    def test_approved_hire_uses_canonical_mutation_and_audit(self):
        pat, sam = self.as_('pat'), self.as_('sam')
        status, _, created = call(
            'POST',
            '/api/requests/create',
            {
                'text': 'Hire Casey New effective 2026-05-01',
                'reason_code': 'new_hire',
            },
            pat,
        )
        self.assertEqual(status, 201)
        self.assertEqual(created['status'], 'Pending approval')
        self.assertEqual(
            call(
                'POST',
                '/api/requests/decide',
                {'id': created['id'], 'decision': 'approve'},
                sam,
            )[0],
            200,
        )

        with app.session() as db:
            event = db.execute(
                """
                SELECT tenant_id, effective_date, after_json
                FROM audit_events
                WHERE tenant_id = 'demo-co' AND op = 'hire_employee'
                  AND effective_date = '2026-05-01'
                """
            ).fetchone()
            self.assertIsNotNone(event)
            after = json.loads(event['after_json'])
            self.assertEqual(after['reason_code'], 'new_hire')
            person = db.execute(
                """
                SELECT person_id FROM persons
                WHERE tenant_id = 'demo-co' AND legal_name = 'Casey New'
                """
            ).fetchone()
            self.assertIsNotNone(person)
            employment = db.execute(
                """
                SELECT status, hire_date FROM employments
                WHERE tenant_id = 'demo-co' AND person_id = ?
                  AND effective_to IS NULL
                """,
                (person['person_id'],),
            ).fetchone()
            self.assertEqual(
                (employment['status'], employment['hire_date']),
                ('active', '2026-05-01'),
            )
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
    def test_logout_without_session_is_safe(self):
        status, cookie, _ = call('POST', '/api/logout', {})
        self.assertEqual(status, 200)
        self.assertIn('Max-Age=0', cookie)
    def test_lockout_after_repeated_failures(self):
        for _ in range(5): call('POST', '/api/login', {'username': 'sam', 'password': 'bad'})
        self.assertEqual(call('POST', '/api/login', {'username': 'sam', 'password': self.creds['sam']})[0], 429)

if __name__ == '__main__': unittest.main()
