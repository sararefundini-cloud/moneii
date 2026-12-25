import unittest,sys,tempfile,os
from pathlib import Path
from decimal import Decimal
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import app

class TestStarter(unittest.TestCase):
    def test_seed_findings(self):
        old=app.DB
        with tempfile.TemporaryDirectory() as tmp:
            app.DB=Path(tmp)/'demo.db'
            try:
                app.init_db()
                with app.connect() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM findings').fetchone()[0],69)
                    self.assertEqual(db.execute("SELECT count(*) FROM findings WHERE severity='High'").fetchone()[0],26)
                    self.assertEqual(db.execute("SELECT count(*) FROM findings WHERE severity='Medium'").fetchone()[0],34)
                app.init_db()
                with app.connect() as db: self.assertEqual(db.execute('SELECT count(*) FROM findings').fetchone()[0],69)
            finally: app.DB=old
    def test_hourly_and_overtime_demo(self):
        e={'pay_type':'hourly','rate':'25.00','termination_date':None}
        self.assertEqual(app.calculate(e,'2026-01-01','2026-01-07','45','100')['gross'],'1187.50')
        self.assertEqual(app.calculate(e,'2026-01-01','2026-01-07','45','100')['net'],'1087.50')
    def test_salary_demo(self):
        e={'pay_type':'salary','rate':'78000.00','termination_date':None}
        self.assertEqual(app.calculate(e,'2026-01-01','2026-01-14','0','100')['gross'],'3000.00')
    def test_termination_flag(self):
        e={'pay_type':'hourly','rate':'25','termination_date':'2026-03-14'}
        self.assertEqual(app.calculate(e,'2026-03-15','2026-03-28',40,0)['status'],'Review required')
        self.assertEqual(app.calculate(e,'2026-03-01','2026-03-14',40,0)['flags'],[])
    def test_invalid_inputs(self):
        e={'pay_type':'hourly','rate':'25','termination_date':None}
        for hours in ('NaN',-1,999):
            with self.assertRaises(ValueError):app.calculate(e,'2026-01-01','2026-01-07',hours,0)
        with self.assertRaises(ValueError):app.calculate(e,'2026-01-07','2026-01-01',40,0)
        with self.assertRaises(ValueError):app.calculate(e,'2026-01-01','2026-01-07',40,2000)

if __name__=='__main__':unittest.main()
