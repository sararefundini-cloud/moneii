"""Life-event workflow: parse -> propose tasks -> separate-person approval -> apply -> audit.
Rule-based (no AI). Proposes follow-ups; makes no tax, benefits or legal determinations."""
import json, re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

STATES = ('Alabama,Alaska,Arizona,Arkansas,California,Colorado,Connecticut,Delaware,Florida,Georgia,Hawaii,Idaho,Illinois,'
 'Indiana,Iowa,Kansas,Kentucky,Louisiana,Maine,Maryland,Massachusetts,Michigan,Minnesota,Mississippi,Missouri,Montana,'
 'Nebraska,Nevada,New Hampshire,New Jersey,New Mexico,New York,North Carolina,North Dakota,Ohio,Oklahoma,Oregon,'
 'Pennsylvania,Rhode Island,South Carolina,South Dakota,Tennessee,Texas,Utah,Vermont,Virginia,Washington,West Virginia,'
 'Wisconsin,Wyoming').split(',')
KINDS = [('relocation', r'\b(moved|moves|relocated|relocating|relocation|moving)\b'),
         ('termination', r'\b(terminated|terminate|resigned|resigns|resign|quit|last day|laid off|fired)\b'),
         ('pay_change', r'\b(?:pay|salary|wage|compensation)\s+(?:changed?|increased?|decreased?|adjusted?|raise|increase|decrease)\b|\b(?:pay|salary)\s+raise\b|\bpay\s+cut\b'),
         ('hire', r'\b(hire|hiring|hired|onboard|onboarding)\b'),
         ('leave', r'\b(medical leave|maternity|paternity|fmla|parental leave|leave of absence|on leave)\b')]
LEAVE_REVIEW = 'LEGAL REVIEW BEFORE APPROVING: FMLA / paternity / parental leave is on record or mentioned. Check eligibility, leave policy, pay at stake, timing and reason with HR compliance or counsel'
SIGNOFF = 'SIGN-OFF'
SIGNOFFS = [SIGNOFF + ' (leave team): confirm any leave requested or approved, eligibility and dates',
            SIGNOFF + ' (pay team): confirm pay and benefits at stake, and final pay']
TASKS = {
 'relocation': ['Confirm new work address with the employee', 'Payroll: review state income-tax withholding for the new state',
                'Benefits: check plan availability in the new state', 'Update work-location record (applied on approval)'],
 'termination': ['Payroll: review final pay, PTO payout and state final-pay timing', 'Benefits: review end date and continuation notices',
                 'IT: schedule system access removal', 'Set termination date (applied on approval)'],
 'pay_change': ['Review updated pay amount (applied on approval)'],
 'hire': ['Create employee record (applied on approval)'],
 'leave': ['Check leave eligibility and notice requirements with HR', 'Payroll: review pay and benefit-deduction impact', 'Notify manager and arrange coverage']}
STATE_SQL = "(SELECT state FROM work_location w WHERE w.employee_id=e.id ORDER BY effective_date DESC,id DESC LIMIT 1)"
PAY_AMOUNT = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?'
HIRE_NAME = re.compile(
    r'\b(?:hire|hiring|hired|onboard(?:ing)?)\s*[:,]?\s+'
    r'(?:(?:a|an|new)\s+)*(?:employee\s+)?'
    r'(.+?)(?=\s+(?:effective|starting|start(?:s|ed)?|on)\b|$)',
    re.IGNORECASE,
)

def _pay_amount(value):
    try:
        amount = Decimal(str(value).replace(',', '').replace('$', '').strip())
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError('Invalid pay amount')
    if not amount.is_finite() or amount < 0 or amount > Decimal('1000000000'):
        raise ValueError('Pay amount out of range')
    try: return format(amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), '.2f')
    except InvalidOperation: raise ValueError('Invalid pay amount')

def now(): return datetime.now(timezone.utc).isoformat()
def _audit(db, action, entity, detail):
    db.execute('INSERT INTO events(at,action,entity,detail) VALUES(?,?,?,?)', (now(), action, entity, detail))

def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS work_location(id INTEGER PRIMARY KEY, employee_id TEXT NOT NULL REFERENCES employees(id),
      state TEXT NOT NULL, effective_date TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY, text TEXT NOT NULL, requester TEXT NOT NULL, kind TEXT,
      employee_id TEXT, params TEXT NOT NULL, problems TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
      decided_by TEXT, decided_at TEXT);
    CREATE TABLE IF NOT EXISTS request_tasks(id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL REFERENCES requests(id),
      title TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Pending');''')
    if db.execute('SELECT count(*) FROM work_location').fetchone()[0] == 0:
        db.execute("INSERT INTO work_location(employee_id,state,effective_date) SELECT id,'Indiana','2026-01-01' FROM employees")

def employees(db):
    return [dict(x) for x in db.execute(f'SELECT e.*,{STATE_SQL} AS work_state FROM employees e ORDER BY e.id')]

def analyze(text, emps):
    t, problems, params = text.lower(), [], {}
    kind = next((k for k, rx in KINDS if re.search(rx, t)), None)
    named = [e for e in emps if e['name'].lower() in t]
    emp = named[0] if len(named) == 1 else None
    if not kind: problems.append('Could not recognize an event type (relocation, termination, pay change, hire or leave).')
    if kind == 'hire':
        hire_name = HIRE_NAME.search(text)
        name = hire_name.group(1).strip(' \t,.;:') if hire_name else ''
        if (
            not name
            or len(name) > 100
            or not any(char.isalpha() for char in name)
            or any(not (char.isalpha() or char in " '-.") for char in name)
        ):
            problems.append('Name the new employee before the effective date.')
        elif any(e['name'].casefold() == name.casefold() for e in emps):
            problems.append('That employee name is already in the roster.')
        else:
            params['legal_name'] = name
    elif not named:
        problems.append('No known employee is named in the request.')
    elif len(named) > 1:
        problems.append('Name exactly one employee per request.')
    m = re.search(r'\b\d{4}-\d{2}-\d{2}\b', text)
    if m:
        try: params['date'] = date.fromisoformat(m.group()).isoformat()
        except ValueError: problems.append('The date is not a valid calendar date.')
    if kind == 'relocation':
        found = [s for s in STATES if re.search(r'\b' + s.lower() + r'\b', t)]
        found = [s for s in found if not any(s != o and s.lower() in o.lower() for o in found)]  # West Virginia, not Virginia
        if len(found) != 1: problems.append('Name exactly one destination state.')
        else:
            params['state'] = found[0]
            if emp and emp['state'] == found[0]: problems.append(f"{emp['name']} already works in {found[0]}.")
    if kind == 'termination':
        if 'date' not in params: problems.append('Termination needs an effective date (YYYY-MM-DD).')
        if emp and emp['termination_date']: problems.append(f"{emp['name']} already has a termination date.")
    if kind == 'pay_change':
        if 'date' not in params: problems.append('Pay change needs an effective date (YYYY-MM-DD).')
        if emp and emp['termination_date']: problems.append(f"{emp['name']} is already terminated.")
        amounts = re.search(
            rf'\bfrom\s+\$?({PAY_AMOUNT})\s+to\s+\$?({PAY_AMOUNT})\b',
            text,
            re.IGNORECASE,
        )
        if not amounts:
            problems.append('Pay change needs old and new amounts, written as "from OLD to NEW".')
        else:
            try:
                old_rate, new_rate = _pay_amount(amounts.group(1)), _pay_amount(amounts.group(2))
                params.update(old_rate=old_rate, new_rate=new_rate)
                if emp and old_rate != _pay_amount(emp['rate']):
                    problems.append('The old pay amount does not match the employee current rate.')
                if old_rate == new_rate:
                    problems.append('The new pay amount must differ from the old amount.')
                if emp:
                    params['pay_type'] = emp['pay_type']
            except ValueError:
                problems.append('Pay amounts must be valid amounts up to 1,000,000,000.')
    if kind == 'hire' and 'date' not in params:
        problems.append('Hire needs an effective date (YYYY-MM-DD).')
    return kind, emp, params, problems

def create(db, data):
    text, who = data.get('text'), data.get('requester')
    if not isinstance(text, str) or not text.strip() or len(text) > 500: raise ValueError('Request text required (max 500 characters)')
    if not isinstance(who, str) or not who.strip() or len(who) > 100: raise ValueError('Requester name required')
    text, who = text.strip(), who.strip()
    emps = [dict(x) for x in db.execute(f'SELECT e.id,e.name,e.pay_type,e.rate,e.termination_date,{STATE_SQL} AS state FROM employees e')]
    kind, emp, params, problems = analyze(text, emps)
    if kind in ('termination', 'pay_change', 'hire'):
        reason_code = data.get('reason_code')
        if not isinstance(reason_code, str) or not re.fullmatch(
            r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', reason_code
        ):
            problems.append('This change needs a valid reason code (1-64 letters, digits, "_" or "-").')
        else:
            params['reason_code'] = reason_code
    status = 'Needs clarification' if problems else 'Pending approval'
    cur = db.execute('INSERT INTO requests(text,requester,kind,employee_id,params,problems,status,created_at) VALUES(?,?,?,?,?,?,?,?)',
                     (text, who, kind, emp['id'] if emp else None, json.dumps(params), json.dumps(problems), status, now()))
    if not problems:
        tasks = list(TASKS[kind])
        if kind == 'termination':
            on_record = db.execute("SELECT 1 FROM requests WHERE kind='leave' AND employee_id=? AND status!='Rejected'", (emp['id'],)).fetchone()
            if on_record or re.search(dict(KINDS)['leave'], text.lower()): tasks.insert(0, LEAVE_REVIEW)
            tasks = SIGNOFFS + tasks
        db.executemany('INSERT INTO request_tasks(request_id,title) VALUES(?,?)', [(cur.lastrowid, t) for t in tasks])
    _audit(db, 'request_created', str(cur.lastrowid), f'{kind or "unrecognized"} by {who}: {status}')
    return {'id': cur.lastrowid, 'status': status}

def _rid(data, key='id'):
    try: return int(data.get(key))
    except (TypeError, ValueError): raise ValueError('Valid ID required')

def decide(db, data):
    rid = _rid(data)
    r = db.execute('SELECT * FROM requests WHERE id=?', (rid,)).fetchone()
    if r is None: raise ValueError('Request not found')
    if r['status'] != 'Pending approval': raise ValueError(f"Request is '{r['status']}'; only pending requests can be decided")
    decision, who = data.get('decision'), data.get('approver')
    if decision not in ('approve', 'reject'): raise ValueError('Decision must be approve or reject')
    if not isinstance(who, str) or not who.strip() or len(who) > 100: raise ValueError('Approver name required')
    who = who.strip()
    if who.lower() == r['requester'].lower(): raise ValueError('Segregation of duties: a requester cannot decide their own request')
    p = json.loads(r['params'])
    if decision == 'approve':
        if r['kind'] == 'relocation':
            db.execute('INSERT INTO work_location(employee_id,state,effective_date) VALUES(?,?,?)',
                       (r['employee_id'], p['state'], p.get('date') or date.today().isoformat()))
        elif r['kind'] == 'termination':
            if db.execute("SELECT 1 FROM request_tasks WHERE request_id=? AND title LIKE 'SIGN-OFF%' AND status!='Done'", (rid,)).fetchone():
                raise ValueError('Blocked: the leave team and pay team must both sign off first')
            if db.execute('SELECT termination_date FROM employees WHERE id=?', (r['employee_id'],)).fetchone()[0]:
                raise ValueError('Employee already has a termination date')
            db.execute('UPDATE employees SET termination_date=? WHERE id=?', (p['date'], r['employee_id']))
        elif r['kind'] == 'pay_change':
            current = db.execute(
                'SELECT rate,termination_date FROM employees WHERE id=?',
                (r['employee_id'],),
            ).fetchone()
            if current['termination_date']:
                raise ValueError('Employee is already terminated')
            if _pay_amount(current['rate']) != p['old_rate']:
                raise ValueError('The employee pay changed after this request was created')
            db.execute(
                'UPDATE employees SET rate=? WHERE id=?',
                (p['new_rate'], r['employee_id']),
            )
    status = 'Approved' if decision == 'approve' else 'Rejected'
    db.execute('UPDATE requests SET status=?,decided_by=?,decided_at=? WHERE id=?', (status, who, now(), rid))
    if status == 'Rejected': db.execute("UPDATE request_tasks SET status='Cancelled' WHERE request_id=? AND status='Pending'", (rid,))
    _audit(db, 'request_' + status.lower(), str(rid), f"{r['kind']} for {r['employee_id']} {status.lower()} by {who}")
    return rid

def complete_task(db, data, actor=None, role=None):
    tid = _rid(data)
    t = db.execute('SELECT t.title,r.requester,t.status,r.status AS rs,t.request_id FROM request_tasks t JOIN requests r ON r.id=t.request_id WHERE t.id=?', (tid,)).fetchone()
    if t is None: raise ValueError('Task not found')
    if t['title'].startswith(SIGNOFF):
        if t['rs'] != 'Pending approval' or t['status'] != 'Pending': raise ValueError('Sign-off is not open')
        if not actor or actor.lower() == t['requester'].lower(): raise ValueError('The requester cannot sign off')
        if db.execute("SELECT 1 FROM request_tasks WHERE request_id=? AND title LIKE ?", (t['request_id'], '%signed by ' + actor)).fetchone():
            raise ValueError('Leave and pay sign-offs need two different people')
        db.execute("UPDATE request_tasks SET status='Done', title=? WHERE id=?", (t['title'] + ' | signed by ' + actor, tid))
        _audit(db, 'signoff', str(tid), f"Request {t['request_id']} signed by {actor}")
        return tid
    if role == 'approver': raise ValueError('Approvers can only record sign-offs')
    if t['rs'] != 'Approved': raise ValueError('Tasks can be completed only after the request is approved')
    if t['status'] != 'Pending': raise ValueError('Task is not pending')
    db.execute("UPDATE request_tasks SET status='Done' WHERE id=?", (tid,))
    _audit(db, 'task_done', str(tid), f"Task on request {t['request_id']} completed")
    return tid

def list_requests(db):
    out = []
    for r in db.execute('SELECT * FROM requests ORDER BY id DESC LIMIT 100'):
        d = dict(r); d['problems'] = json.loads(d['problems']); d.pop('params')
        d['tasks'] = [dict(t) for t in db.execute('SELECT id,title,status FROM request_tasks WHERE request_id=? ORDER BY id', (r['id'],))]
        out.append(d)
    return out

def summary(db):
    q = lambda s: db.execute(s).fetchone()[0]
    return {'employees': q('SELECT count(*) FROM employees'), 'pending': q("SELECT count(*) FROM requests WHERE status='Pending approval'"),
            'clarify': q("SELECT count(*) FROM requests WHERE status='Needs clarification'"),
            'tasks': q("SELECT count(*) FROM request_tasks WHERE status='Pending'")}
