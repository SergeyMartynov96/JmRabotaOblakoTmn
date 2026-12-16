import datetime as dt,unittest
from unittest.mock import patch
from lifemart.run import Job
from lifemart.config import BRANCHES
from test_rules import revenue
class Procurement(unittest.TestCase):
    def test_reads_labeled_total_without_su_requests(self):
        day=dt.date(2026,12,15);rows=revenue();supp=[['День недели','Дата','ИванПро','СУММА ГОТОВАЯ+ЯПОНИЯ'],[],[],[],['вт','15.12.2026','500','500']]
        job=Job('morning',False)
        with patch('lifemart.run.csv_sheet',return_value=supp),patch('lifemart.run.date_verified'):
            job.procurement(BRANCHES[0],day,rows)
        self.assertEqual(len(job.plans),1)
        self.assertEqual(job.plans[0][1],BRANCHES[0].revenue_gid)
        self.assertEqual(job.plans[0][4],'500')
    def test_preserves_filled_procurement(self):
        day=dt.date(2026,12,15);rows=revenue();rows[4][9]='123'
        supp=[['День недели','Дата','ИванПро','СУММА ГОТОВАЯ+ЯПОНИЯ'],[],[],[],['вт','15.12.2026','500','500']]
        job=Job('morning',False)
        with patch('lifemart.run.csv_sheet',return_value=supp),patch('lifemart.run.date_verified'):
            job.procurement(BRANCHES[0],day,rows)
        self.assertFalse(job.plans)
