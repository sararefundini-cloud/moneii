"""Job-description library and versioned employer drafts. No Glassdoor scraping."""
import csv,io
from datetime import datetime,timezone

def now(): return datetime.now(timezone.utc).isoformat()
def setup(db):
 db.executescript('''
 CREATE TABLE IF NOT EXISTS occupation_reference(code TEXT PRIMARY KEY,title TEXT NOT NULL,description TEXT NOT NULL,source_version TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS job_descriptions(id INTEGER PRIMARY KEY,occupation_code TEXT REFERENCES occupation_reference(code),job_title TEXT NOT NULL,department TEXT NOT NULL,created_by TEXT NOT NULL,created_at TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS jd_versions(id INTEGER PRIMARY KEY,job_id INTEGER NOT NULL REFERENCES job_descriptions(id),version INTEGER NOT NULL,summary TEXT NOT NULL,duties TEXT NOT NULL,qualifications TEXT NOT NULL,status TEXT NOT NULL,author TEXT NOT NULL,created_at TEXT NOT NULL,approved_by TEXT,approved_at TEXT,UNIQUE(job_id,version));
 ''')
def import_onet(db,text,actor):
 if not isinstance(text,str) or len(text)>500000: raise ValueError('CSV must be text under 500KB per batch')
 reader=csv.DictReader(io.StringIO(text.lstrip('\ufeff')))
 if not {'O*NET-SOC Code','Title','Description'}.issubset(reader.fieldnames or []): raise ValueError('Expected O*NET Occupation Data CSV columns')
 count=0
 for row in reader:
  code,title,desc=(row[k].strip() for k in ('O*NET-SOC Code','Title','Description'))
  if not code or not title or len(code)>20 or len(title)>150 or len(desc)>2000: raise ValueError('Invalid occupation row')
  db.execute('INSERT INTO occupation_reference VALUES(?,?,?,?) ON CONFLICT(code) DO UPDATE SET title=excluded.title,description=excluded.description,source_version=excluded.source_version',(code,title,desc,'O*NET 31.0'))
  count+=1
 return count
def draft(db,d,actor):
 code=d.get('occupation_code') or None
 if code and not db.execute('SELECT 1 FROM occupation_reference WHERE code=?',(code,)).fetchone(): raise ValueError('Unknown occupation code')
 title=d.get('job_title'); dept=d.get('department'); summary=d.get('summary'); duties=d.get('duties'); quals=d.get('qualifications')
 for value in (title,dept,summary,duties,quals):
  if not isinstance(value,str) or not value.strip() or len(value)>5000: raise ValueError('All job-description fields required (max 5000)')
 t=now();cur=db.execute('INSERT INTO job_descriptions(occupation_code,job_title,department,created_by,created_at) VALUES(?,?,?,?,?)',(code,title.strip(),dept.strip(),actor,t))
 db.execute('INSERT INTO jd_versions(job_id,version,summary,duties,qualifications,status,author,created_at) VALUES(?,?,?,?,?,?,?,?)',(cur.lastrowid,1,summary.strip(),duties.strip(),quals.strip(),'Draft',actor,t))
 return cur.lastrowid
def revise(db,d,actor):
 try: jid=int(d.get('id'))
 except (ValueError,TypeError): raise ValueError('Valid job ID required')
 last=db.execute('SELECT * FROM jd_versions WHERE job_id=? ORDER BY version DESC LIMIT 1',(jid,)).fetchone()
 if last is None: raise ValueError('Job description not found')
 fields=[d.get(k) for k in ('summary','duties','qualifications')]
 if any(not isinstance(v,str) or not v.strip() or len(v)>5000 for v in fields): raise ValueError('Complete revised content required')
 db.execute('INSERT INTO jd_versions(job_id,version,summary,duties,qualifications,status,author,created_at) VALUES(?,?,?,?,?,?,?,?)',(jid,last['version']+1,*[v.strip() for v in fields],'Draft',actor,now()))
 return last['version']+1
def approve(db,d,actor):
 try: jid=int(d.get('id'))
 except (ValueError,TypeError): raise ValueError('Valid job ID required')
 last=db.execute('SELECT * FROM jd_versions WHERE job_id=? ORDER BY version DESC LIMIT 1',(jid,)).fetchone()
 if last is None or last['status']!='Draft': raise ValueError('Latest version must be a draft')
 if last['author']==actor: raise ValueError('Author cannot approve own description')
 db.execute("UPDATE jd_versions SET status='Approved',approved_by=?,approved_at=? WHERE id=?",(actor,now(),last['id']))
 return last['id']
