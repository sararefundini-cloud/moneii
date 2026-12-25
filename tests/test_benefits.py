import unittest, sqlite3
import benefits

class BenefitTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        benefits.setup(self.db)
        self.case=benefits.create(self.db,dict(employee_ref='DEMO-1',reason='Manager guidance',explanation='Incorrect deadline reported',plan_name='Demo medical',requested_action='Late enrollment'))
    def tearDown(self): self.db.close()
    def review(self, **changes):
        data=dict(id=self.case,status='Approved',reviewer='Demo reviewer',rationale='Review documented',authority='Plan section 2 (illustrative)',evidence_reference='demo-attachment')
        data.update(changes)
        return benefits.transition(self.db,data)
    def test_initial_case(self):
        self.assertEqual(self.db.execute('select status from benefit_cases').fetchone()[0],'Open')
    def test_no_approval_without_authority(self):
        with self.assertRaisesRegex(ValueError,'Approval blocked'): self.review(authority='')
        self.assertEqual(self.db.execute('select status from benefit_cases').fetchone()[0],'Open')
    def test_no_approval_without_evidence(self):
        with self.assertRaisesRegex(ValueError,'Approval blocked'): self.review(evidence_reference='')
    def test_review_history(self):
        self.review(status='Denied',authority='',evidence_reference='')
        self.assertEqual(self.db.execute('select count(*) from benefit_case_events').fetchone()[0],2)
        with self.assertRaises(ValueError): self.review()
        self.review(status='Appealed')
        self.assertEqual(self.db.execute('select count(*) from benefit_case_events').fetchone()[0],3)
    def test_approval_with_references(self):
        self.review()
        self.assertEqual(self.db.execute('select status from benefit_cases').fetchone()[0],'Approved')
    def test_invalid_reason(self):
        with self.assertRaises(ValueError): benefits.create(self.db,dict(employee_ref='X',reason='Auto approved',explanation='x',plan_name='x',requested_action='x'))

if __name__=='__main__': unittest.main()
