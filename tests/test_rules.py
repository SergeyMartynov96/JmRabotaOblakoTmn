import datetime as dt,unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch,MagicMock
from lifemart.config import BRANCHES,BOOK,FOOD
from lifemart.rules import supplier,revenue_layout,supplier_layout,amount,nonzero_reason
from lifemart.run import Job,guard
from metrics_lib.core import StructureError

def revenue():
    rows=[['']*16 for _ in range(34)]
    for c,v in {2:'выручка',3:'списания',5:'УВ',6:'OSA 20:00',9:'закуп факт',12:'по накладным'}.items():rows[2][c]=v
    rows[13][6]='14.12-20.12'
    rows[14][10:16]=['% списания','СГ закуп','цех','расходка','порча','марк/дегуст']
    rows[24][10:16]=['СГ ротация','СГ товароб.','СГ мин. сум.','СГ ручное','СГ мин. ост.','СГ пост.']
    for i in range(7):
        rows[3+i][0]=f'{14+i}.12';rows[15+i][9]=f'{14+i}.12';rows[25+i][9]=f'{14+i}.12'
    return rows
class Rules(unittest.TestCase):
    def test_isolation(self):
        self.assertEqual({b.department for b in BRANCHES},{284,248})
        self.assertTrue(all(b.book==BOOK for b in BRANCHES))
    def test_aliases(self):
        self.assertEqual(supplier('ИП Иванча Василий Иванович'),'ИванПро')
        self.assertEqual(supplier('Индивидуальный Предприниматель Мамадалиев Мухаммадали Арипович'),'Абзалов')
        self.assertIsNone(supplier('ИП Можейко Ирина Фаридовна (праздники)'))
        self.assertIsNone(supplier('ИП БАЙОГЛУ АЙХАН'))
        self.assertEqual(supplier('ЗАВОД ЕКБ (РЦ)'),'Завод ЕКБ')
        self.assertIn('Назарян',FOOD)
    def test_no_tops_and_combined_cause(self):
        r,h,targets,reasons=revenue_layout(revenue(),dt.date(2026,12,15))
        self.assertEqual((r,h),(4,2));self.assertNotIn('tops',targets)
        self.assertEqual(reasons['marketing_tasting'],[(16,15)])
        self.assertEqual(targets['revenue'],[(4,2),(15,6)])
    def test_missing_or_duplicate_date_fails(self):
        rows=revenue();rows[4][0]='14.12'
        with self.assertRaises(StructureError):revenue_layout(rows,dt.date(2026,12,15))
    def test_supplier_same_legal_entity_cannot_have_two_columns(self):
        rows=[['День недели','Дата','ИванПро','Иванча'],[],[],[],['пн','15.12.2026']]
        with self.assertRaises(StructureError):supplier_layout(rows,dt.date(2026,12,15))
    def test_rounding_and_zero(self):
        self.assertEqual(amount(Decimal('1.50')),'2');self.assertFalse(nonzero_reason(Decimal('0')))
    def test_plan_preserves_formula_and_zero(self):
        job=Job('morning',False)
        for v in ['0','=""','—','123']:
            job.plan(BRANCHES[0],172573548,[[v]],0,0,'10',dt.date(2026,12,15),(0,0))
        self.assertFalse(job.plans);self.assertEqual(job.preserved,4)
    def test_only_blank_planned(self):
        job=Job('morning',False);job.plan(BRANCHES[0],172573548,[['']],0,0,'10',dt.date(2026,12,15),(0,0))
        self.assertEqual(len(job.plans),1)
    def test_foreign_business_date_stops(self):
        with self.assertRaises(StructureError):guard(dt.date(2001,1,1))
    def test_verified_writer_preserves_concurrent_edit(self):
        day=dt.date(2026,12,15);job=Job('morning',True);job.plans=[(BRANCHES[0],172573548,4,2,'10',day,(4,0))]
        sheet=MagicMock();sheet.put_blank.return_value=False
        with patch('lifemart.run.guard'),patch('lifemart.run.date_verified'),patch('lifemart.run.RevenueSheet',return_value=sheet):
            self.assertEqual(job.execute(None,day),0)
        self.assertEqual(job.preserved,1)
    def test_column_change_stops_write(self):
        day=dt.date(2026,12,15);job=Job('morning',True)
        job.plan(BRANCHES[0],172573548,revenue(),4,2,'10',day,(4,0))
        sheet=MagicMock();sheet.anchor_value.side_effect=[('date','verified'),('string','другой показатель')]
        with patch('lifemart.run.guard'),patch('lifemart.run.date_verified'),patch('lifemart.run.RevenueSheet',return_value=sheet):
            with self.assertRaises(StructureError):job.execute(None,day)
        sheet.put_blank.assert_not_called()
if __name__=='__main__':unittest.main()
