"""Effective-dated HR master and unified exception registry, local demo only."""
from datetime import date,datetime,timezone
from decimal import Decimal,InvalidOperation

KINDS={'Payroll','Benefits','Data quality','Compensation','Timekeeping','Employee records','Compliance'}
STATES={'Open','Investigating','Escalated','Resolved','Dismissed'}
def now(): return datetime.now(timezone.utc).isoformat()
def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS employee_versions(id INTEGER PRIMARY KEY, employee_id TEXT NOT NULL REFERENCES employees(id),
      effective_date TEXT NOT NULL, department TEXT NOT NULL, position TEXT NOT NULL, manager_id TEXT,
      employment_status TEXT NOT NULL, pay_rate TEXT NOT NULL, changed_by TEXT NOT NULL, created_at TEXT NOT NULL,
      UNIQUE(employee_id,effective_date));
    CREATE TABLE IF NOT EXISTS exceptions(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, source_ref TEXT NOT NULL,
      description TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Open', created_by TEXT NOT NULL, created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL, UNIQUE(kind,source_ref));
    CREATE TABLE IF NOT EXISTS exception_events(id INTEGER PRIMARY KEY, exception_id INTEGER NOT NULL REFERENCES exceptions(id),
      at TEXT NOT NULL, actor TEXT NOT NULL, previous_status TEXT, status TEXT NOT NULL, note TEXT NOT NULL);
    ''')
def change_employee(db,d,actor):
    eid=d.get('employee_id')
    if not isinstance(eid,str) or not db.execute('SELECT 1 FROM employees WHERE id=?',(eid,)).fetchone(): raise ValueError('Unknown employee')
    try: effective=date.fromisoformat(d.get('effective_date','')).isoformat()
    except (ValueError,TypeError): raise ValueError('Valid effective date required')
    fields=[d.get(x) for x in ('department','position','employment_status','pay_rate')]
    if any(not isinstance(x,str) or not x.strip() or len(x)>100 for x in fields): raise ValueError('Complete department, position, status and rate required')
    if fields[2] not in {'Active','Leave','Terminated'}: raise ValueError('Invalid employment status')
    try: rate=Decimal(fields[3])
    except InvalidOperation: raise ValueError('Invalid pay rate')
    if not rate.is_finite() or rate<0 or rate>1000000000: raise ValueError('Invalid pay rate')
    manager=d.get('manager_id') or None
    if manager and (manager==eid or not db.execute('SELECT 1 FROM employees WHERE id=?',(manager,)).fetchone()): raise ValueError('Invalid manager')
    if db.execute('SELECT 1 FROM employee_versions WHERE employee_id=? AND effective_date=?',(eid,effective)).fetchone():
        raise ValueError('An employee version already exists for this date; no silent overwrite')
    cur=db.execute('INSERT INTO employee_versions(employee_id,effective_date,department,position,manager_id,employment_status,pay_rate,changed_by,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
      (eid,effective,fields[0].strip(),fields[1].strip(),manager,fields[2],str(rate),actor,now()))
    return cur.lastrowid
def create_exception(db,d,actor):
    kind=d.get('kind'); ref=d.get('source_ref'); desc=d.get('description')
    if kind not in KINDS: raise ValueError('Invalid exception kind')
    if not isinstance(ref,str) or not ref.strip() or len(ref)>100: raise ValueError('Valid source reference required')
    if not isinstance(desc,str) or not desc.strip() or len(desc)>2000: raise ValueError('Description required')
    t=now()
    cur=db.execute('INSERT INTO exceptions(kind,source_ref,description,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?)',
      (kind,ref.strip(),desc.strip(),actor,t,t))
    db.execute('INSERT INTO exception_events(exception_id,at,actor,previous_status,status,note) VALUES(?,?,?,?,?,?)',
      (cur.lastrowid,t,actor,None,'Open','Created'))
    return cur.lastrowid
def review_exception(db,d,actor):
    try: eid=int(d.get('id'))
    except (TypeError,ValueError): raise ValueError('Valid exception ID required')
    status=d.get('status'); note=d.get('note')
    if status not in STATES or not isinstance(note,str) or not note.strip() or len(note)>2000: raise ValueError('Valid status and note required')
    old=db.execute('SELECT status FROM exceptions WHERE id=?',(eid,)).fetchone()
    if not old: raise ValueError('Exception not found')
    if old['status'] in {'Resolved','Dismissed'}: raise ValueError('Closed exceptions cannot be overwritten')
    t=now(); db.execute('UPDATE exceptions SET status=?,updated_at=? WHERE id=?',(status,t,eid))
    db.execute('INSERT INTO exception_events(exception_id,at,actor,previous_status,status,note) VALUES(?,?,?,?,?,?)',
      (eid,t,actor,old['status'],status,note.strip()))
    return eid
