"""Benefits exception case tracking. Demo only; no legal eligibility decisions."""
from datetime import datetime, timezone

STATUSES = {'Open', 'Investigating', 'Needs evidence', 'Escalated', 'Approved', 'Denied', 'Withdrawn', 'Appealed'}
REASONS = {'Manager guidance', 'Employee missed deadline', 'HR communication', 'System access', 'Life event', 'Other'}

def now():
    return datetime.now(timezone.utc).isoformat()

def required(data, key, maxlen=500):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > maxlen:
        raise ValueError(f'{key} is required (max {maxlen} characters)')
    return value.strip()

def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS benefit_cases(
      id INTEGER PRIMARY KEY, employee_ref TEXT NOT NULL, reason TEXT NOT NULL,
      explanation TEXT NOT NULL, plan_name TEXT NOT NULL, requested_action TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'Open', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS benefit_case_events(
      id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES benefit_cases(id),
      at TEXT NOT NULL, previous_status TEXT, status TEXT NOT NULL,
      reviewer TEXT NOT NULL, rationale TEXT NOT NULL, authority TEXT NOT NULL,
      evidence_reference TEXT NOT NULL);
    ''')
    cols={r[1] for r in db.execute('PRAGMA table_info(benefit_cases)')}
    if 'created_by' not in cols: db.execute("ALTER TABLE benefit_cases ADD COLUMN created_by TEXT NOT NULL DEFAULT 'legacy-unknown'")

def create(db, data):
    employee = required(data, 'employee_ref', 100)
    reason = required(data, 'reason', 80)
    if reason not in REASONS: raise ValueError('Invalid reason')
    explanation = required(data, 'explanation', 2000)
    plan = required(data, 'plan_name', 200)
    action = required(data, 'requested_action', 500)
    actor=data.get('requester','legacy-unknown')
    at = now()
    cur = db.execute('INSERT INTO benefit_cases(employee_ref,reason,explanation,plan_name,requested_action,created_at,updated_at,created_by) VALUES(?,?,?,?,?,?,?,?)',
                     (employee, reason, explanation, plan, action, at, at, actor))
    db.execute('INSERT INTO benefit_case_events(case_id,at,previous_status,status,reviewer,rationale,authority,evidence_reference) VALUES(?,?,?,?,?,?,?,?)',
               (cur.lastrowid, at, None, 'Open', 'System', 'Case received; no eligibility determination', '', ''))
    return cur.lastrowid

def transition(db, data):
    try: case_id = int(data.get('id'))
    except (ValueError, TypeError): raise ValueError('Valid case ID required')
    row = db.execute('SELECT * FROM benefit_cases WHERE id=?', (case_id,)).fetchone()
    if row is None: raise ValueError('Case not found')
    status = required(data, 'status', 40)
    if status not in STATUSES: raise ValueError('Invalid status')
    if status == 'Open':
        raise ValueError('Cases cannot be moved back to Open; record a new case instead')
    if row['status'] in {'Approved','Denied','Withdrawn'} and status != 'Appealed':
        raise ValueError('Closed cases may only move to Appealed; preserve prior decision')
    if status == 'Appealed' and row['status'] not in {'Approved','Denied','Withdrawn'}:
        raise ValueError('Only closed cases can be appealed')
    if status == row['status']:
        raise ValueError(f"Case is already {status}")
    reviewer = required(data, 'reviewer', 150)
    if row['created_by'].strip().lower()==reviewer.strip().lower(): raise ValueError('Segregation of duties: requester cannot review own benefit case')
    rationale = required(data, 'rationale', 2000)
    authority = data.get('authority', '')
    evidence = data.get('evidence_reference', '')
    if not isinstance(authority, str) or len(authority) > 1000: raise ValueError('Invalid authority')
    if not isinstance(evidence, str) or len(evidence) > 1000: raise ValueError('Invalid evidence reference')
    if status == 'Approved':
        if not authority.strip() or not evidence.strip():
            raise ValueError('Approval blocked: document plan/legal authority and evidence reference')
        if 'pending' in authority.lower() or 'unknown' in authority.lower():
            raise ValueError('Approval blocked: unresolved authority')
    at = now()
    db.execute('UPDATE benefit_cases SET status=?,updated_at=? WHERE id=?', (status,at,case_id))
    db.execute('INSERT INTO benefit_case_events(case_id,at,previous_status,status,reviewer,rationale,authority,evidence_reference) VALUES(?,?,?,?,?,?,?,?)',
               (case_id,at,row['status'],status,reviewer,rationale,authority.strip(),evidence.strip()))
    return case_id
