import unittest,sqlite3,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import hr_core,benefits
class NewFeatures(unittest.TestCase):
 def setUp(self):
  self.db=sqlite3.connect(':memory:');self.db.row_factory=sqlite3.Row;self.db.execute('PRAGMA foreign_keys=ON')
  self.db.executescript("CREATE TABLE employees(id TEXT PRIMARY KEY,name TEXT,pay_type TEXT,rate TEXT,termination_date TEXT); INSERT INTO employees VALUES('DEMO-1','Example','hourly','25',NULL);")
  hr_core.setup(self.db);benefits.setup(self.db)
 def tearDown(self):self.db.close()
 def test_effective_dated_history_and_no_overwrite(self):
  data=dict(employee_id='DEMO-1',effective_date='2026-04-01',department='HR',position='Analyst',employment_status='Active',pay_rate='25')
  hr_core.change_employee(self.db,data,'pat')
  with self.assertRaisesRegex(ValueError,'already exists'):hr_core.change_employee(self.db,data,'pat')
  data['effective_date']='2026-05-01';data['pay_rate']='26';hr_core.change_employee(self.db,data,'pat')
  self.assertEqual(self.db.execute('SELECT count(*) FROM employee_versions').fetchone()[0],2)
 def test_manager_and_rate_validation(self):
  d=dict(employee_id='DEMO-1',effective_date='2026-04-01',department='HR',position='Analyst',employment_status='Active',pay_rate='NaN')
  with self.assertRaises(ValueError):hr_core.change_employee(self.db,d,'pat')
  d['pay_rate']='25';d['manager_id']='DEMO-1'
  with self.assertRaises(ValueError):hr_core.change_employee(self.db,d,'pat')
 def test_unified_case_history(self):
  eid=hr_core.create_exception(self.db,dict(kind='Payroll',source_ref='SIM-1',description='Mismatch'),'pat')
  hr_core.review_exception(self.db,dict(id=eid,status='Resolved',note='Verified demo'),'pat')
  self.assertEqual(self.db.execute('SELECT count(*) FROM exception_events').fetchone()[0],2)
  with self.assertRaises(ValueError):hr_core.review_exception(self.db,dict(id=eid,status='Open',note='Reopen'),'pat')
 def test_benefit_self_approval_blocked(self):
  d=dict(employee_ref='DEMO-1',reason='Manager guidance',explanation='Late',plan_name='Demo',requested_action='Enroll',requester='admin')
  eid=benefits.create(self.db,d)
  review=dict(id=eid,status='Approved',reviewer='admin',rationale='demo',authority='Plan 1',evidence_reference='EV-1')
  with self.assertRaisesRegex(ValueError,'Segregation'):benefits.transition(self.db,review)
  review['reviewer']='sam';benefits.transition(self.db,review)
  self.assertEqual(self.db.execute('SELECT status FROM benefit_cases WHERE id=?',(eid,)).fetchone()[0],'Approved')
if __name__=='__main__':unittest.main()
