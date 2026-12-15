"""Fictional-data performance documentation and termination readiness checks."""
from datetime import date,datetime,timezone
KINDS={'Performance review','Coaching','Performance improvement plan','Employee response','Employee relations note'}
def now():return datetime.now(timezone.utc).isoformat()
def setup(db):
 db.executescript('''
 CREATE TABLE IF NOT EXISTS performance_records(id INTEGER PRIMARY KEY, employee_id TEXT NOT NULL REFERENCES employees(id),
 kind TEXT NOT NULL, occurred_on TEXT NOT NULL, summary TEXT NOT NULL, author TEXT NOT NULL, created_at TEXT NOT NULL,
 acknowledged_at TEXT, acknowledgment_note TEXT);
 CREATE TABLE IF NOT EXISTS termination_reviews(id INTEGER PRIMARY KEY, employee_id TEXT NOT NULL REFERENCES employees(id),
 proposed_date TEXT NOT NULL, reason TEXT NOT NULL, documentation_status TEXT NOT NULL,
 reviewer TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL);
 ''')
def record(db,d,actor):
 eid=d.get('employee_id'); kind=d.get('kind'); summary=d.get('summary'); day=d.get('occurred_on')
 if not isinstance(eid,str) or not db.execute('SELECT 1 FROM employees WHERE id=?',(eid,)).fetchone():raise ValueError('Unknown employee')
 if kind not in KINDS:raise ValueError('Invalid documentation type')
 try:day=date.fromisoformat(day).isoformat()
 except (ValueError,TypeError):raise ValueError('Valid date required')
 if not isinstance(summary,str) or not summary.strip() or len(summary)>4000:raise ValueError('Summary required (max 4000)')
 cur=db.execute('INSERT INTO performance_records(employee_id,kind,occurred_on,summary,author,created_at) VALUES(?,?,?,?,?,?)',
 (eid,kind,day,summary.strip(),actor,now()))
 return cur.lastrowid
def acknowledge(db,d,actor):
 try:rid=int(d.get('id'))
 except (TypeError,ValueError):raise ValueError('Valid record ID required')
 row=db.execute('SELECT * FROM performance_records WHERE id=?',(rid,)).fetchone()
 if not row:raise ValueError('Record not found')
 if row['acknowledged_at']:raise ValueError('Acknowledgment already recorded')
 note=d.get('note','')
 if not isinstance(note,str) or len(note)>1000:raise ValueError('Invalid note')
 # Demo admin-entered acknowledgment, NOT employee-authenticated signature.
 db.execute('UPDATE performance_records SET acknowledged_at=?,acknowledgment_note=? WHERE id=?',(now(),f'Recorded by {actor}; receipt only, not agreement. {note}',rid))
 return rid
def readiness(db,d,actor):
 eid=d.get('employee_id'); reason=d.get('reason'); day=d.get('proposed_date'); note=d.get('note','')
 if not isinstance(eid,str) or not db.execute('SELECT 1 FROM employees WHERE id=?',(eid,)).fetchone():raise ValueError('Unknown employee')
 try:day=date.fromisoformat(day).isoformat()
 except (ValueError,TypeError):raise ValueError('Valid proposed date required')
 if not isinstance(reason,str) or not reason.strip() or len(reason)>500:raise ValueError('Reason required')
 if not isinstance(note,str) or len(note)>2000:raise ValueError('Invalid note')
 kinds={r[0] for r in db.execute('SELECT kind FROM performance_records WHERE employee_id=? AND occurred_on<=?',(eid,day))}
 missing=[k for k in ('Performance review','Coaching','Performance improvement plan') if k not in kinds]
 status='Documentation found for listed categories' if not missing else 'Review missing documentation: '+', '.join(missing)
 cur=db.execute('INSERT INTO termination_reviews(employee_id,proposed_date,reason,documentation_status,reviewer,note,created_at) VALUES(?,?,?,?,?,?,?)',
 (eid,day,reason.strip(),status,actor,note,now()))
 return {'id':cur.lastrowid,'documentation_status':status,'missing':missing,'warning':'Not a legal eligibility determination; missing reviews do not automatically prohibit termination.'}
