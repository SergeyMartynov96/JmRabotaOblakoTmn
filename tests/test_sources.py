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

class BrowserFallback(unittest.TestCase):
    def test_transient_authentication_read_retries_once_in_browser(self):
        import urllib.error
        from lifemart.sources import Sources
        class Fake(Sources):
            calls=0
            def reasons(self,b,day):
                self.calls+=1
                if self.calls==1:raise urllib.error.URLError('temporary')
                return {'sg_purchase':1}
            def browser_fallback(self):self._browser_attempted=True
        source=Fake();result=source.read('reasons',BRANCHES[0],dt.date(2026,12,15))
        self.assertEqual(source.calls,2);self.assertEqual(result,{'sg_purchase':1})
    def test_denied_http_response_is_not_bypassed(self):
        import urllib.error
        from lifemart.sources import Sources
        class Fake(Sources):
            def reasons(self,b,day):raise urllib.error.HTTPError('https://su.lifemart.ru/',403,'forbidden',{},None)
            def browser_fallback(self):raise AssertionError('Do not bypass a denied response')
        with self.assertRaises(urllib.error.HTTPError):Fake().read('reasons',BRANCHES[0],dt.date(2026,12,15))
    def test_invalid_certificate_is_not_bypassed(self):
        import urllib.error,ssl
        from lifemart.sources import Sources
        class Fake(Sources):
            def reasons(self,b,day):raise urllib.error.URLError(ssl.SSLCertVerificationError('invalid certificate'))
            def browser_fallback(self):raise AssertionError('Do not bypass TLS verification')
        with self.assertRaises(urllib.error.URLError):Fake().read('reasons',BRANCHES[0],dt.date(2026,12,15))
