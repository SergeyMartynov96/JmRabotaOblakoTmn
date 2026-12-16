import datetime as dt,unittest
from decimal import Decimal
from lifemart.sources import Sources
from lifemart.config import BRANCHES
from metrics_lib.core import StructureError

class SourceRules(unittest.TestCase):
    def test_existing_supplier_card_is_not_requested(self):
        branch=BRANCHES[0];day=dt.date(2026,12,15);calls=[]
        def row(ident,name):
            v=['',ident,'14.12.2026','15.12.2026','15.12.2026','',branch.title,'',name,'На рассмотрении','','100']
            return '<tr>'+''.join('<td>'+s+'</td>' for s in v)+'</tr>'
        report='<table>'+row('1234567','ИП Мурачев Михаил Анатольевич')+row('1234568','КИСЕЛЬ')+'</table>'
        card='<table>'+''.join('<tr><td>'+k+'</td><td>'+v+'</td></tr>' for k,v in [('Подразделение',branch.title),('Поставщик','ИП Мурачев Михаил Анатольевич'),('Дата привоза заявки','15.12.2026')])+'<tr><td class="supply-total-price">100</td></tr></table>'
        class Fake(Sources):
            def order_read(self,path,data=None):
                calls.append(path)
                if 'report' in path:return report
                if path.endswith('/1234567'):return card
                raise AssertionError('Filled supplier must not be fetched')
        result=Fake().orders(branch,[day],wanted={(day,'Мурачев')})
        self.assertEqual(result[(day,'Мурачев')],Decimal(100))
        self.assertEqual(len(calls),2)
    def test_su_application_changes_are_forbidden(self):
        for path,data in [('/turnover/supplyRequest/update/1234567',{}),('/turnover/supplyRequest/view/1234567',{})]:
            with self.assertRaises(StructureError):Sources().order_read(path,data)
