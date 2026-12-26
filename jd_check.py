"""A pay change needs a current job description review before approval."""
from datetime import datetime, timedelta, timezone

DDL = 'CREATE TABLE IF NOT EXISTS pay_jd_checks(request_id INTEGER PRIMARY KEY,job_id INTEGER,version INTEGER,reviewed_by TEXT,reviewed_at TEXT)'


def _current(db, job_id):
    return db.execute('SELECT version,status FROM jd_versions WHERE job_id=? ORDER BY version DESC LIMIT 1', (job_id,)).fetchone()


def record(db, data, actor):
    db.execute(DDL)
    rid, job_id = int(data.get('id') or 0), int(data.get('job_id') or 0)
    r = db.execute('SELECT kind,status,requester FROM requests WHERE id=?', (rid,)).fetchone()
    if not r or r['kind'] != 'pay_change' or r['status'] != 'Pending approval':
        raise ValueError('No pending pay change with that number')
    if actor.lower() == r['requester'].lower():
        raise ValueError('The requester cannot confirm the job description')
    v = _current(db, job_id)
    if not v or v['status'] != 'Approved':
        raise ValueError('Choose an approved job description')
    now = datetime.now(timezone.utc).isoformat()
    db.execute('INSERT OR REPLACE INTO pay_jd_checks VALUES(?,?,?,?,?)', (rid, job_id, v['version'], actor, now))
    return rid


def require(db, rid):
    db.execute(DDL)
    r = db.execute('SELECT kind FROM requests WHERE id=?', (rid,)).fetchone()
    if not r or r['kind'] != 'pay_change':
        return
    c = db.execute('SELECT * FROM pay_jd_checks WHERE request_id=?', (rid,)).fetchone()
    if c:
        v = _current(db, c['job_id'])
        fresh = datetime.fromisoformat(c['reviewed_at']) > datetime.now(timezone.utc) - timedelta(days=365)
        if fresh and v['status'] == 'Approved' and v['version'] == c['version']:
            return
    raise ValueError('Blocked: confirm a current, approved job description before this pay change')
