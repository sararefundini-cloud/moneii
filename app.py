"""Local-only demonstration server. Not production-safe or an actual payroll service."""
import csv, io, ipaddress, json, sqlite3, os, logging
from contextlib import contextmanager
import benefits, workflow, auth, hr_core, job_descriptions, performance, compensation_sources
import jd_check, activity, command_queue, audit_log, reconciliation
from http.cookies import SimpleCookie
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import date, datetime, timezone
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get('MONEII_DB', str(ROOT / 'data' / 'demo.sqlite3')))
SEED = ROOT / 'data' / 'audit_findings.csv'
AUDIT_CSV_COLUMNS = (
    'event_id', 'operation_id', 'tenant_id', 'op', 'actor_id',
    'entity_type', 'entity_id', 'effective_date', 'recorded_at',
    'schema_version', 'before_json', 'after_json', 'detail',
)


def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    return db


@contextmanager
def session():
    db = connect()
    try:
        with db: yield db      # commit on success, roll back on error
    finally:
        db.close()             # sqlite3's own `with` does NOT close the connection


HR, APPR = {'hr_staff', 'admin'}, {'approver', 'admin'}
CAN = {'/api/requests/create': HR, '/api/requests/task': HR | APPR, '/api/requests/jd-review': APPR, '/api/requests/decide': APPR, '/api/findings/update': HR,
       '/api/payroll/simulate': HR, '/api/benefits/create': HR, '/api/benefits/transition': APPR, '/api/hr/change': HR, '/api/exceptions/create': HR, '/api/exceptions/review': HR, '/api/performance/create': HR, '/api/performance/acknowledge': HR, '/api/performance/readiness': HR, '/api/jd/import': {'admin'}, '/api/jd/create': HR, '/api/jd/revise': HR, '/api/jd/approve': APPR, '/api/wages/import-oews': {'admin'}, '/api/wages/import-mwe': {'admin'}, '/api/wages/careeronestop': HR,
       '/api/mutations': HR}
ALLOWED_HOSTS = {'127.0.0.1:8765', 'localhost:8765'}
ALLOWED_ORIGINS = {'http://127.0.0.1:8765', 'http://localhost:8765'}
def _configured_values(name, default):
    raw = os.environ.get(name)
    return set(default if raw is None else (value.strip() for value in raw.split(',') if value.strip()))


ALLOWED_HOSTS = _configured_values('MONEII_ALLOWED_HOSTS', ALLOWED_HOSTS)
ALLOWED_ORIGINS = _configured_values('MONEII_ALLOWED_ORIGINS', ALLOWED_ORIGINS)
HTTPS_ENABLED = os.environ.get('MONEII_HTTPS', '0') == '1'
try:
    TRUSTED_PROXIES = tuple(
        ipaddress.ip_network(value.strip(), strict=False)
        for value in os.environ.get('MONEII_TRUSTED_PROXIES', '').split(',')
        if value.strip()
    )
except ValueError as exc:
    raise RuntimeError('MONEII_TRUSTED_PROXIES must contain valid IP addresses or CIDRs') from exc


def init_db():
    creds = {}
    with session() as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS findings(id INTEGER PRIMARY KEY, severity TEXT, check_id TEXT, check_name TEXT,
          record_type TEXT, record_id TEXT, employee_id TEXT, department TEXT, detected TEXT, expected TEXT,
          suggested TEXT, status TEXT NOT NULL DEFAULT 'Open', note TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at TEXT NOT NULL, action TEXT NOT NULL,
          entity TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS employees(id TEXT PRIMARY KEY, name TEXT NOT NULL, pay_type TEXT NOT NULL,
          rate TEXT NOT NULL, termination_date TEXT);
        CREATE TABLE IF NOT EXISTS payroll_runs(id INTEGER PRIMARY KEY, employee_id TEXT NOT NULL,
          period_start TEXT NOT NULL, period_end TEXT NOT NULL, hours TEXT NOT NULL, gross TEXT NOT NULL,
          deductions TEXT NOT NULL, net TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
          FOREIGN KEY(employee_id) REFERENCES employees(id));
        ''')
        benefits.setup(db)
        performance.setup(db)
        job_descriptions.setup(db)
        compensation_sources.setup(db)
        if db.execute('SELECT count(*) FROM findings').fetchone()[0] == 0:
            with SEED.open(newline='', encoding='utf-8-sig') as f:
                for row in csv.DictReader(f):
                    db.execute('''INSERT INTO findings(severity,check_id,check_name,record_type,record_id,employee_id,department,detected,expected,suggested)
                    VALUES(?,?,?,?,?,?,?,?,?,?)''', tuple(row[k] for k in ['Severity','Check Id','Check Name','Record Type','Record Id','Employee Id','Department','Detected Value','Expected Rule','Suggested Fix']))
        if db.execute('SELECT count(*) FROM employees').fetchone()[0] == 0:
            db.executemany('INSERT INTO employees VALUES(?,?,?,?,?)', [
                ('DEMO-001','Alex Example','hourly','25.00','2026-03-14'),
                ('DEMO-002','Jordan Sample','salary','78000.00',None),
                ('DEMO-003','Taylor Test','hourly','21.50',None)])
        workflow.setup(db)
        hr_core.setup(db)
        command_queue.setup(db)   # canonical mutation layer (additive)
        creds = auth.setup(db)
    return creds


def money(v):
    try:
        d = Decimal(str(v))
        if not d.is_finite() or d < 0 or d > Decimal('1000000000'): raise ValueError('Amount out of range')
        return d.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError('Invalid monetary amount')


def calculate(employee, start, end, hours, deductions):
    start_date, end_date = date.fromisoformat(start), date.fromisoformat(end)
    if start_date > end_date: raise ValueError('Start date must not exceed end date')
    try: hrs = Decimal(str(hours))
    except InvalidOperation: raise ValueError('Hours must be a number')
    if not hrs.is_finite() or hrs < 0 or hrs > 744: raise ValueError('Hours out of range')
    rate = money(employee['rate']); deduction = money(deductions)
    if employee['pay_type'] == 'hourly':
        # Demonstration: hours above 40 treated as overtime for ONE WEEK only.
        # Real overtime depends on workweeks, jurisdictions and other rules.
        gross = min(hrs,Decimal('40'))*rate + max(hrs-Decimal('40'),Decimal('0'))*rate*Decimal('1.5')
    else:
        # Demo assumes 26 equal biweekly periods; not a compliant payroll rule.
        gross = rate / Decimal('26')
    gross = money(gross)
    if deduction > gross: raise ValueError('Deductions exceed gross pay')
    termination = employee['termination_date']
    flags = []
    days = (end_date - start_date).days + 1
    if employee['pay_type'] == 'hourly' and hrs > 40 and days > 7:
        flags.append(f'Overtime was computed as if all hours fell in ONE workweek, but the period spans {days} days; this may overstate pay. Enter one week at a time.')
    if employee['pay_type'] == 'salary' and days != 14:
        flags.append(f'Salary demo assumes a 14-day biweekly period; this period is {days} days, so the amount is not pro-rated.')
    if termination and end_date > date.fromisoformat(termination):
        flags.append('Payment period extends beyond recorded termination. Review final wages, PTO and severance before release.')
    return {'gross':str(gross),'deductions':str(deduction),'net':str(money(gross-deduction)),
            'flags':flags,'status':'Review required' if flags else 'Simulated'}


def audit(db, action, entity, detail):
    db.execute('INSERT INTO events(at,action,entity,detail) VALUES(?,?,?,?)',
               (datetime.now(timezone.utc).isoformat(),action,entity,detail))


def import_audit_csv(db, content, tenant_id):
    try:
        reader = csv.DictReader(io.StringIO(content, newline=''))
        headers = reader.fieldnames
        if (headers is None or len(headers) != len(set(headers))
                or set(headers) != set(AUDIT_CSV_COLUMNS)):
            raise ValueError('CSV header does not match the audit export format')
        rows = list(reader)
    except csv.Error as exc:
        raise ValueError('Invalid audit CSV') from exc

    if not rows:
        raise ValueError('CSV must contain at least one audit event')
    if len(rows) > 500:
        raise ValueError('CSV contains too many audit events')

    seen_event_ids = set()
    operation_metadata = {}
    for row in rows:
        if None in row or any(row.get(column) is None for column in AUDIT_CSV_COLUMNS):
            raise ValueError('CSV row has an invalid number of fields')
        if row['tenant_id'] != tenant_id:
            raise ValueError('CSV row tenant_id does not match the authenticated tenant')
        for column in ('event_id', 'operation_id', 'op', 'actor_id', 'entity_type',
                       'entity_id', 'recorded_at', 'schema_version'):
            if not row[column].strip():
                raise ValueError(f'CSV row is missing {column}')
        if row['event_id'] in seen_event_ids:
            raise ValueError('CSV contains a duplicate event_id')
        seen_event_ids.add(row['event_id'])
        for column in ('before_json', 'after_json'):
            if row[column]:
                try:
                    json.loads(row[column])
                except json.JSONDecodeError as exc:
                    raise ValueError(f'CSV row has invalid {column}') from exc

        metadata = (row['tenant_id'], row['op'], row['actor_id'])
        existing_metadata = operation_metadata.setdefault(row['operation_id'], metadata)
        if existing_metadata != metadata:
            raise ValueError('CSV rows conflict on operation_id')

    for event_id in seen_event_ids:
        if db.execute(
            'SELECT 1 FROM audit_events WHERE event_id = ?', (event_id,)
        ).fetchone():
            raise ValueError('CSV contains an event_id that already exists')

    for operation_id, (row_tenant, op, actor_id) in operation_metadata.items():
        existing = db.execute(
            'SELECT tenant_id, op, actor_id FROM applied_operations WHERE operation_id = ?',
            (operation_id,),
        ).fetchone()
        if existing:
            if existing['tenant_id'] != tenant_id:
                raise ValueError('CSV operation_id belongs to another tenant')
            if (existing['op'], existing['actor_id']) != (op, actor_id):
                raise ValueError('CSV operation_id conflicts with existing audit metadata')
        else:
            first_row = next(row for row in rows if row['operation_id'] == operation_id)
            db.execute(
                '''
                INSERT INTO applied_operations
                    (operation_id, tenant_id, applied_at, op, actor_id)
                VALUES (?, ?, ?, ?, ?)
                ''',
                (operation_id, row_tenant, first_row['recorded_at'], op, actor_id),
            )

    db.executemany(
        '''
        INSERT INTO audit_events (
            event_id, operation_id, tenant_id, op, actor_id, entity_type,
            entity_id, effective_date, recorded_at, schema_version,
            before_json, after_json, detail
        ) VALUES (
            :event_id, :operation_id, :tenant_id, :op, :actor_id, :entity_type,
            :entity_id, :effective_date, :recorded_at, :schema_version,
            :before_json, :after_json, :detail
        )
        ''',
        rows,
    )
    return len(rows)


class Handler(BaseHTTPRequestHandler):
    def is_https_request(self):
        if HTTPS_ENABLED:
            return True
        try:
            peer = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return False
        if not any(peer in proxy for proxy in TRUSTED_PROXIES):
            return False
        return self.headers.get('X-Forwarded-Proto', '').strip().lower() == 'https'

    def current_user(self, db):
        c = SimpleCookie(self.headers.get('Cookie', ''))
        return auth.user_for(db, c['session'].value) if 'session' in c else None

    def respond(self, status, obj, headers=None):
        self._pending = (status, obj, headers)  # sent only AFTER the DB transaction commits (see _flush)

    def _flush(self):
        if self._pending: self._send(*self._pending)

    def do_GET(self):
        self._pending = None; self._get(); self._flush()

    def do_POST(self):
        self._pending = None; self._post(); self._flush()

    def _send(self, status, obj, headers=None):
        raw=obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(status)
        headers = headers or {}
        self.send_header('Content-Type', headers.get('Content-Type', 'application/json; charset=utf-8'))
        self.send_header('Content-Length',str(len(raw)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        if self.is_https_request():
            self.send_header('Strict-Transport-Security','max-age=31536000; includeSubDomains')
        for k,v in headers.items():
            if k != 'Content-Type':
                self.send_header(k,v)
        self.end_headers(); self.wfile.write(raw)

    def check_origin(self):
        # Blocks DNS-rebinding (foreign Host) and cross-site writes (foreign Origin).
        if self.headers.get('Host','') not in ALLOWED_HOSTS: raise PermissionError('Unexpected Host header')
        origin=self.headers.get('Origin')
        if origin is not None and origin not in ALLOWED_ORIGINS: raise PermissionError('Cross-origin request refused')

    def body(self):
        if self.headers.get('Content-Type','').split(';')[0].strip().lower()!='application/json':
            raise ValueError('Content-Type must be application/json')
        try: n=int(self.headers.get('Content-Length','0'))
        except ValueError: raise ValueError('Invalid Content-Length')
        if n < 0 or n > 20000: raise ValueError('Invalid or oversized request body')
        obj=json.loads(self.rfile.read(n))
        if not isinstance(obj,dict): raise ValueError('Expected JSON object')
        return obj

    def csv_body(self):
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'text/csv':
            raise ValueError('Content-Type must be text/csv')
        try: n = int(self.headers.get('Content-Length', '0'))
        except ValueError: raise ValueError('Invalid Content-Length')
        if n <= 0 or n > 20000: raise ValueError('Invalid or oversized request body')
        raw = self.rfile.read(n)
        if len(raw) != n: raise ValueError('Incomplete request body')
        try: return raw.decode('utf-8-sig')
        except UnicodeDecodeError as exc: raise ValueError('CSV must be UTF-8') from exc

    def _get(self):
        try: self.check_origin()
        except PermissionError as e: return self.respond(403,{'error':str(e)})
        path=urlparse(self.path).path
        if path=='/': path='/index.html'
        if path.startswith('/api/'):
            with session() as db:
                user=self.current_user(db)
                if user is None: return self.respond(401,{'error':'Sign in required'})
                if path=='/api/me': return self.respond(200,user)
                if path in {'/api/benefits/cases','/api/benefits/events','/api/payroll','/api/events','/api/employees','/api/requests','/api/hr/history','/api/exceptions','/api/exceptions/events'} and user['role'] not in HR|APPR:
                    return self.respond(403,{'error':'Role cannot read these records'})
                if path in {'/api/benefits/cases','/api/benefits/events','/api/payroll','/api/events','/api/employees','/api/requests','/api/hr/history','/api/exceptions','/api/exceptions/events'} and user['role']=='approver' and path in {'/api/payroll','/api/events','/api/employees','/api/hr/history'}:
                    return self.respond(403,{'error':'Role cannot read these records'})
                if path in {'/api/performance/records','/api/performance/readiness'}:
                    if user['role'] not in HR: return self.respond(403,{'error':'Restricted HR documentation'})
                    if path=='/api/performance/records':
                        return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM performance_records ORDER BY id DESC LIMIT 200')])
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM termination_reviews ORDER BY id DESC LIMIT 100')])
                if path=='/api/wages':
                    if user['role'] not in HR: return self.respond(403,{'error':'Compensation data access restricted'})
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM wage_references ORDER BY id DESC LIMIT 2000')])
                if path=='/api/jd/occupations':
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM occupation_reference ORDER BY title LIMIT 1500')])
                if path=='/api/jd/list':
                    return self.respond(200,[dict(x) for x in db.execute('SELECT j.*,v.version,v.status,v.summary,v.duties,v.qualifications,v.author,v.approved_by FROM job_descriptions j JOIN jd_versions v ON v.job_id=j.id WHERE v.version=(SELECT MAX(version) FROM jd_versions WHERE job_id=j.id) ORDER BY j.id DESC')])
                if path=='/api/jd/history':
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM jd_versions ORDER BY job_id,version')])
                if path=='/api/hr/history':
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM employee_versions ORDER BY employee_id,effective_date DESC')])
                if path=='/api/exceptions':
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM exceptions ORDER BY id DESC')])
                if path=='/api/exceptions/events':
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM exception_events ORDER BY id DESC LIMIT 500')])
                if path=='/api/benefits/cases':
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM benefit_cases ORDER BY id DESC')])
                if path=='/api/benefits/events':
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM benefit_case_events ORDER BY id DESC LIMIT 500')])
                if path=='/api/requests':
                    return self.respond(200,{'summary':workflow.summary(db),'requests':workflow.list_requests(db)})
                if path=='/api/findings':
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM findings ORDER BY id')])
                if path=='/api/employees':
                    return self.respond(200,workflow.employees(db))
                if path=='/api/payroll':
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM payroll_runs ORDER BY id DESC LIMIT 100')])
                if path=='/api/activity':
                    return self.respond(200,activity.listing(db,user['tenant_id']))
                if path=='/api/events':
                    return self.respond(200,[dict(x) for x in db.execute('SELECT * FROM events ORDER BY id DESC LIMIT 200')])
                if path=='/api/mutations/audit':
                    return self.respond(200, audit_log.list_events(db, tenant_id=user['tenant_id'], limit=200))
                if path=='/api/audit/export':
                    rows = db.execute(
                        '''
                        SELECT event_id, operation_id, tenant_id, op, actor_id,
                               entity_type, entity_id, effective_date, recorded_at,
                               schema_version, before_json, after_json, detail
                        FROM audit_events
                        WHERE tenant_id = ?
                        ORDER BY recorded_at ASC, event_id ASC
                        ''',
                        (user['tenant_id'],),
                    ).fetchall()
                    output = io.StringIO(newline='')
                    writer = csv.DictWriter(output, fieldnames=AUDIT_CSV_COLUMNS, lineterminator='\n')
                    writer.writeheader()
                    writer.writerows(dict(row) for row in rows)
                    return self.respond(
                        200,
                        output.getvalue().encode('utf-8'),
                        {
                            'Content-Type': 'text/csv; charset=utf-8',
                            'Content-Disposition': 'attachment; filename="audit-events.csv"',
                        },
                    )
                if path=='/api/mutations/pending':
                    return self.respond(200, command_queue.list_pending(db, user['tenant_id']))
                if path=='/api/mutations/reconcile':
                    return self.respond(200, reconciliation.run_reconciliation(db, user['tenant_id']))
            return self.respond(404,{'error':'Not found'})
        if path not in ('/index.html','/app.js','/style.css'):
            return self.respond(404,{'error':'Not found'})
        p=ROOT/'static'/path.lstrip('/')
        content=p.read_bytes()
        self.send_response(200)
        self.send_header('Content-Type',{'html':'text/html','js':'text/javascript','css':'text/css'}[p.suffix[1:]]+'; charset=utf-8')
        self.send_header('Content-Length',str(len(content)))
        self.send_header('X-Content-Type-Options','nosniff')
        if self.is_https_request():
            self.send_header('Strict-Transport-Security','max-age=31536000; includeSubDomains')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers(); self.wfile.write(content)

    def _post(self):
        path=urlparse(self.path).path
        try:
            self.check_origin()
            if path == '/api/audit/import':
                with session() as db:
                    user = self.current_user(db)
                    if user is None:
                        return self.respond(401, {'error': 'Sign in required'})
                    if user['role'] not in HR:
                        return self.respond(403, {'error': 'Your role cannot do this'})
                    imported = import_audit_csv(
                        db, self.csv_body(), user['tenant_id'],
                    )
                    return self.respond(201, {'imported': imported})
            data=self.body()
            with session() as db:
                if path=='/api/login':
                    tok,u=auth.login(db,data.get('username'),data.get('password'))
                    cookie=f'session={tok}; HttpOnly; SameSite=Strict; Path=/; Max-Age={auth.TTL}'
                    if self.is_https_request(): cookie += '; Secure'
                    return self.respond(200,u,{'Set-Cookie':cookie})
                if path=='/api/logout':
                    c=SimpleCookie(self.headers.get('Cookie',''))
                    if 'session' in c:
                        auth.logout(db,c['session'].value)
                    cookie='session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'
                    if self.is_https_request(): cookie += '; Secure'
                    return self.respond(200,{'ok':True},{'Set-Cookie':cookie})
                user=self.current_user(db)
                if user is None: return self.respond(401,{'error':'Sign in required'})
                if path in CAN and user['role'] not in CAN[path]: return self.respond(403,{'error':'Your role cannot do this'})
                data.update({'requester':user['username'],'approver':user['username'],'reviewer':user['username']})  # identity from the session, never the client
                actor=user['username']
                saves={
                    '/api/hr/change': lambda: {'id':hr_core.change_employee(db,data,actor)},
                    '/api/exceptions/create': lambda: {'id':hr_core.create_exception(db,data,actor)},
                    '/api/exceptions/review': lambda: {'id':hr_core.review_exception(db,data,actor)},
                    '/api/jd/import': lambda: {'imported':job_descriptions.import_onet(db,data.get('csv'),actor)},
                    '/api/jd/create': lambda: {'id':job_descriptions.draft(db,data,actor)},
                    '/api/jd/revise': lambda: {'version':job_descriptions.revise(db,data,actor)},
                    '/api/jd/approve': lambda: {'id':job_descriptions.approve(db,data,actor)},
                    '/api/wages/import-oews': lambda: {'imported':compensation_sources.import_oews(db,data.get('csv'),data.get('year'))},
                    '/api/wages/import-mwe': lambda: {'imported':compensation_sources.import_mwe(db,data.get('csv'),data.get('year'))},
                    '/api/wages/careeronestop': lambda: compensation_sources.careeronestop_lookup(data.get('keyword'),data.get('location')),
                    '/api/performance/create': lambda: {'id':performance.record(db,data,actor)},
                    '/api/performance/acknowledge': lambda: {'id':performance.acknowledge(db,data,actor)},
                    '/api/performance/readiness': lambda: performance.readiness(db,data,actor),
                }
                if path in saves:
                    result=saves[path]()
                    audit(db,path[5:].replace('/','_'),str(result.get('id','')),f'By {actor}')
                    return self.respond(200,result)
                if path=='/api/benefits/create':
                    case_id=benefits.create(db,data)
                    audit(db,'benefit_case_created',str(case_id),'Benefits request received')
                    return self.respond(201,{'id':case_id,'status':'Open'})
                if path=='/api/benefits/transition':
                    case_id=benefits.transition(db,data)
                    audit(db,'benefit_case_review',str(case_id),f"Status set to {data.get('status')} by {str(data.get('reviewer'))[:50]}")
                    return self.respond(200,{'id':case_id,'ok':True})
                if path=='/api/requests/create':
                    return self.respond(201,workflow.create(db,data))
                if path=='/api/requests/jd-review':
                    rid=jd_check.record(db,data,user['username'])
                    audit(db,'jd_review',str(rid),f"Job description confirmed by {user['username']}")
                    return self.respond(200,{'id':rid,'ok':True})
                if path=='/api/requests/decide':
                    if data.get('decision')=='approve':
                        jd_check.require(db,int(data.get('id') or 0))
                    before=activity.states(db)
                    rid=workflow.decide(db,data)
                    activity.record_hire(
                        db,rid,user['username'],user['tenant_id']
                    )
                    activity.record_relocation(
                        db,rid,user['username'],user['tenant_id'],before
                    )
                    activity.record_termination(
                        db,rid,user['username'],user['tenant_id'],before
                    )
                    activity.record_compensation_change(
                        db,rid,user['username'],user['tenant_id'],before
                    )
                    return self.respond(200,{'id':rid,'ok':True})
                if path=='/api/requests/task':
                    return self.respond(200,{'id':workflow.complete_task(db,data,user['username'],user['role']),'ok':True})
                if path=='/api/findings/update':
                    fid=int(data.get('id',0)); status=data.get('status'); note=data.get('note','')
                    if status not in ('Open','Investigating','Resolved','Dismissed') or not isinstance(note,str) or len(note)>1000:
                        raise ValueError('Invalid status or note')
                    result=db.execute('UPDATE findings SET status=?,note=? WHERE id=?',(status,note,fid))
                    if not result.rowcount: return self.respond(404,{'error':'Finding not found'})
                    audit(db,'finding_review',str(fid),f'Status: {status}; note: {note[:100]}')
                    return self.respond(200,{'ok':True})
                if path=='/api/payroll/simulate':
                    emp_id=data.get('employee_id')
                    if not isinstance(emp_id,str): raise ValueError('employee_id must be text')
                    employee=db.execute('SELECT * FROM employees WHERE id=?',(emp_id,)).fetchone()
                    if employee is None: raise ValueError('Unknown employee')
                    start=data.get('period_start'); end=data.get('period_end')
                    calc=calculate(employee,start,end,data.get('hours',0),data.get('deductions',0))
                    cur=db.execute('''INSERT INTO payroll_runs(employee_id,period_start,period_end,hours,gross,deductions,net,status,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)''',(employee['id'],start,end,str(data.get('hours',0)),calc['gross'],calc['deductions'],calc['net'],calc['status'],datetime.now(timezone.utc).isoformat()))
                    audit(db,'payroll_simulation',str(cur.lastrowid),'Simulated only; '+calc['status'])
                    return self.respond(200,{'id':cur.lastrowid,**calc})
                if path=='/api/mutations':
                    outcome = command_queue.submit_canonical(
                        db, data, actor_id=user['username'],
                        tenant_id=user['tenant_id'], role=user['role'],
                    )
                    status_code = {'applied': 200, 'pending': 202, 'duplicate': 200, 'rejected': 400}.get(outcome.get('status'), 400)
                    return self.respond(status_code, outcome)
            return self.respond(404,{'error':'Not found'})
        except auth.AuthError as e:
            return self.respond(e.status,{'error':str(e)})
        except PermissionError as e:
            return self.respond(403,{'error':str(e)})
        except (ValueError,KeyError,TypeError,OverflowError,ArithmeticError,json.JSONDecodeError) as e:
            return self.respond(400,{'error':str(e)})
        except sqlite3.Error:
            logging.exception('database error')
            return self.respond(500,{'error':'Internal database error'})


def main():
    creds=init_db()
    if creds:
        print('FIRST RUN: one-time demo passwords (shown once, stored only as hashes):')
        for u,p in creds.items(): print(f'  {u}: {p}')
    print('Open http://127.0.0.1:8765 (local demonstration only)')
    ThreadingHTTPServer(('127.0.0.1',8765),Handler).serve_forever()

if __name__=='__main__': main()
