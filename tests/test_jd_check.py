import sqlite3, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jd_check


class PayChangeReviewTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:'); self.db.row_factory = sqlite3.Row
        self.db.executescript('''CREATE TABLE requests(id INTEGER,kind TEXT,status TEXT,requester TEXT);
            CREATE TABLE jd_versions(job_id INTEGER,version INTEGER,status TEXT);
            INSERT INTO requests VALUES(1,'pay_change','Pending approval','pat');
            INSERT INTO jd_versions VALUES(7,1,'Approved');''')

    def test_blocked_until_reviewed_and_again_after_revision(self):
        with self.assertRaises(ValueError): jd_check.require(self.db, 1)
        with self.assertRaises(ValueError): jd_check.record(self.db, {'id': 1, 'job_id': 7}, 'pat')
        jd_check.record(self.db, {'id': 1, 'job_id': 7}, 'sam')
        jd_check.require(self.db, 1)
        self.db.execute("INSERT INTO jd_versions VALUES(7,2,'Draft')")
        with self.assertRaises(ValueError): jd_check.require(self.db, 1)
