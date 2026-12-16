import unittest,sqlite3,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import compensation_sources as c,job_descriptions as j
class SourceTests(unittest.TestCase):
 def setUp(self):
  self.db=sqlite3.connect(':memory:');self.db.row_factory=sqlite3.Row;c.setup(self.db);j.setup(self.db)
 def tearDown(self):self.db.close()
 def test_oews_normalized_and_upsert(self):
  text='OCC_CODE,OCC_TITLE,AREA_TITLE,A_PCT10,A_PCT25,A_MEDIAN,A_PCT75,A_PCT90,A_MEAN\n13-2011,Accountants,Demo Metro,40,50,60,70,80,62\n'
  self.assertEqual(c.import_oews(self.db,text,'2025'),1)
  self.assertEqual(c.import_oews(self.db,text,'2025'),1)
  self.assertEqual(self.db.execute('select count(*) from wage_references').fetchone()[0],1)
  self.assertEqual(self.db.execute('select median from wage_references').fetchone()[0],'60')
 def test_mwe_normalized_import(self):
  text='occupation_code,occupation_title,area,work_level,mean_hourly\n13-2011,Accountants,Demo Metro,3,42.50\n'
  self.assertEqual(c.import_mwe(self.db,text,'2025'),1)
  self.assertEqual(self.db.execute('select wage_type from wage_references').fetchone()[0],'hourly-level:3')
 def test_onet_occupation_and_jd_approval(self):
  text='O*NET-SOC Code,Title,Description\n13-2011.00,Accountants,Examine financial records\n'
  self.assertEqual(j.import_onet(self.db,text,'admin'),1)
  jid=j.draft(self.db,dict(occupation_code='13-2011.00',job_title='Staff Accountant',department='Finance',summary='Demo summary',duties='Demo duties',qualifications='Demo qualifications'),'pat')
  with self.assertRaises(ValueError):j.approve(self.db,dict(id=jid),'pat')
  j.approve(self.db,dict(id=jid),'sam')
  self.assertEqual(self.db.execute('select status from jd_versions').fetchone()[0],'Approved')
 def test_invalid_and_unconfigured_sources(self):
  with self.assertRaises(ValueError):c.import_oews(self.db,'bad,header\n1,2','2025')
  import unittest.mock
  with unittest.mock.patch.dict('os.environ',{},clear=True):
   with self.assertRaises(ValueError):c.careeronestop_lookup('Accountant','Indiana')
if __name__=='__main__':unittest.main()
