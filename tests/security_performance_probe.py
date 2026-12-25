"""Standalone repeatable measurements and negative security probes; synthetic data only."""
import sys, tempfile, time, statistics, json, sqlite3
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import app, benefits, auth

def timed(fn, n):
    samples=[]
    for _ in range(n):
        t=time.perf_counter_ns(); fn(); samples.append((time.perf_counter_ns()-t)/1e6)
    s=sorted(samples)
    return {'n':n,'min_ms':round(s[0],4),'median_ms':round(statistics.median(s),4),'p95_ms':round(s[max(0,int(.95*n)-1)],4),'max_ms':round(s[-1],4)}

with tempfile.TemporaryDirectory() as tmp:
    old=app.DB; app.DB=Path(tmp)/'probe.sqlite3'
    try:
        creds=app.init_db()
        with app.session() as db:
            n=db.execute('select count(*) from findings').fetchone()[0]
            measures={}
            emp={'pay_type':'hourly','rate':'25.00','termination_date':'2026-03-14'}
            measures['payroll_calculation']=timed(lambda:app.calculate(emp,'2026-03-01','2026-03-07',45,10),1000)
            measures['findings_read_69']=timed(lambda:list(db.execute('select * from findings')),300)
            data={'employee_ref':'DEMO','reason':'Manager guidance','explanation':'Fictional case','plan_name':'Demo','requested_action':'Review'}
            measures['benefit_case_create']=timed(lambda:benefits.create(db,data),200)
            measures['password_hash_check']=timed(lambda:auth.check_pw(creds['pat'],db.execute("select pw from users where username='pat'").fetchone()[0]),20)
            # Confirm privilege read paths have no role-specific check (source-level observation)
            source=Path(app.__file__).read_text()
            cases_segment=source.split("if path=='/api/benefits/cases':",1)[1].split("if path=='/api/benefits/events':",1)[0]
            reads_unrestricted=('user[\'role\']' not in cases_segment and 'CAN[' not in cases_segment)
            # Simulate business logic: same identity creates and approves a benefit case
            cid=benefits.create(db,data)
            benefits.transition(db,dict(id=cid,status='Approved',reviewer='admin',rationale='demo',authority='demo-plan-section',evidence_reference='demo-evidence'))
            same_actor_allowed=db.execute('select status from benefit_cases where id=?',(cid,)).fetchone()[0]=='Approved'
            print(json.dumps({'audit_findings':n,'timings':measures,'security_probes':{'benefit_cases_get_no_role_guard_in_handler':reads_unrestricted,'benefit_case_same_actor_approval_allowed_in_business_logic':same_actor_allowed,'auth_cookie_secure_attribute_present':"Secure;" in source}},indent=2))
    finally: app.DB=old
