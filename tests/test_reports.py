import datetime as dt,unittest
from decimal import Decimal
from unittest.mock import patch
from lifemart.config import BRANCHES
from reports.run import caption
from reports.sheets import preflight_week
from reports.core import weekly_period
from metrics_lib.core import StructureError
from test_rules import revenue
class Reports(unittest.TestCase):
    def test_caption_has_no_date_or_yesterday_and_two_osa(self):
        text=caption(BRANCHES[0],[Decimal('50'),Decimal('60')])
        self.assertTrue(text.startswith('ПиС5\n'))
        self.assertNotIn('за вчера',text);self.assertNotIn('2026',text)
        self.assertIn('OSA 11:00 50,0%',text);self.assertIn('OSA 20:00 60,0%',text)
    def test_complete_table_needs_no_inventory_tops(self):
        rows=revenue()
        for c in [2,3,5,6,9,12]:rows[4][c]='1'
        rows[15][6]='1'
        with patch('reports.sheets.csv_sheet',return_value=rows),patch('reports.sheets.date_verified'):
            self.assertEqual(preflight_week(BRANCHES[0],dt.date(2026,12,15)),0)
        rows[4][2]=''
        with patch('reports.sheets.csv_sheet',return_value=rows),patch('reports.sheets.date_verified'):
            with self.assertRaises(StructureError):preflight_week(BRANCHES[0],dt.date(2026,12,15))
    def test_monday_report_uses_completed_week(self):
        self.assertEqual(weekly_period(dt.date(2026,12,14)),(dt.date(2026,12,7),dt.date(2026,12,14)))
