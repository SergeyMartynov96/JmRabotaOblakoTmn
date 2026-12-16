import datetime as dt,json,re,time,urllib.request,urllib.parse,urllib.error
from collections import defaultdict
from decimal import Decimal
from metrics_lib.core import Report,StructureError,text,number,revenue_report,writeoff_report
from metrics_lib.session import ReportSUReports
from metrics_lib.document import Document
from metrics_lib.extended_io import BIReports,BILinks
from metrics_lib.extended_core import daily_query,bi_rows,bi_percent,bi_reasons
from .config import BRANCHES,FOOD
from .rules import supplier

class Sources:
    def __init__(self):self.client=ReportSUReports();self.cache={};self.bi=None;self._browser_attempted=False;self._pw=None;self._browser=None
    def read(self,kind,b,day):
        cache=(kind,b.department,day)
        if cache in self.cache:
            if isinstance(self.cache[cache],Exception):raise self.cache[cache]
            return self.cache[cache]
        try:
            try:result=getattr(self,kind)(b,day)
            except (TimeoutError,urllib.error.URLError) as exc:
                import ssl
                if isinstance(exc,urllib.error.HTTPError) or isinstance(getattr(exc,'reason',None),ssl.SSLCertVerificationError) or self._browser_attempted:raise
                self.browser_fallback()
                result=getattr(self,kind)(b,day)
        except Exception as exc:self.cache[cache]=exc;raise
        self.cache[cache]=result;return result
    def browser_fallback(self):
        self._browser_attempted=True
        from playwright.sync_api import sync_playwright
        import shutil
        from reports.session import report_bi
        print('SU: bounded browser sign-in fallback',flush=True)
        self._pw=sync_playwright().start()
        self._browser=self._pw.chromium.launch(headless=True,executable_path=shutil.which('google-chrome'))
        self.bi=report_bi(self._browser,self.client);self.bi.authenticate()
    def close(self):
        if self.bi is not None:self.bi.close()
        if self._browser is not None:self._browser.close()
        if self._pw is not None:self._pw.stop()
    def request(self,path,data=None):
        context=getattr(self.client,'report_context',None)
        if context is None:return self.client.request(path,data)
        parsed=urllib.parse.urlsplit(path)
        allowed=('/receipts/receiptsGeneral/ajax_report','/turnover/writeOffAct/report','/turnover/waybill/report')
        if parsed.scheme or parsed.netloc or parsed.path not in allowed or (data is not None and parsed.path!=allowed[0]):raise StructureError('Только чтение согласованных отчётов СУ')
        url='https://su.lifemart.ru'+path
        if data is None:response=context.request.get(url,timeout=180000)
        else:response=context.request.post(url,data=urllib.parse.urlencode(data,doseq=True).encode(),headers={'Content-Type':'application/x-www-form-urlencoded'},timeout=180000)
        observed=urllib.parse.urlsplit(response.url)
        if response.status!=200 or (observed.scheme,observed.netloc,observed.path)!=('https','su.lifemart.ru',parsed.path):raise StructureError('Не подтверждён источник отчёта СУ')
        html=response.text()
        if 'LoginForm[password]' in html:raise StructureError('Истекла сессия отчётов СУ')
        return html
    def revenue(self,b,day):
        self.client.ensure_authenticated()
        html=self.request('/receipts/receiptsGeneral/ajax_report',{'department[]':[str(x.department) for x in BRANCHES],
            'brandId':'','format':'1','date_s':day.strftime('%d.%m.%Y'),'date_do':day.strftime('%d.%m.%Y'),'day_of_week[]':['all'],'night':'2'})
        return revenue_report(html,b.title,day)
    def writeoff(self,b,day):return writeoff_report(self.client.writeoff(b,day),b.title,day)
    def invoice_source(self,b,day):
        self.client.ensure_authenticated()
        params={'Waybill[insert_date_from]':day.strftime('%d.%m.%Y'),'Waybill[insert_date_to]':day.strftime('%d.%m.%Y'),
                'Waybill[recipient_id][]':b.department,'Waybill[itemsOnPage]':'1000','yt19':'Сформировать'}
        html=self.request('/turnover/waybill/report?'+urllib.parse.urlencode(params))
        return html
    def invoices(self,b,day):
        html=self.invoice_source(b,day)
        if re.search(r'Waybill_page(?:=|%3D)[2-9]',html):raise StructureError('Накладные разбиты на страницы')
        doc=Report();doc.feed(html);total=Decimal(0);recognized=False
        for _,rows in doc.tables:
            for i,head in enumerate(rows):
                h=[text(x) for x in head]
                if 'сумма с ндс' not in h:continue
                recognized=True
                cols={k:h.index(k) for k in ('подразделение','подразделение получения товара','контрагент','дата и время приема товара','сумма с ндс')}
                for row in rows[i+1:]:
                    if len(row)<=max(cols.values()):continue
                    receiver=row[cols['подразделение получения товара']].strip() or row[cols['подразделение']].strip()
                    if not receiver:continue
                    if text(receiver)!=text(b.title) or not row[cols['дата и время приема товара']].startswith(day.strftime('%d.%m.%Y')):raise StructureError('Чужая дата или филиал накладной')
                    if supplier(row[cols['контрагент']]) in FOOD:total+=number(row[cols['сумма с ндс']])
        if not recognized:raise StructureError('Не распознаны накладные')
        return total
    def _bi(self,kind,b,day):
        if self.bi is None:self.bi=HTTPBI(self.client)
        p=self.bi.read(kind,b,day)
        result=p['result'][0]
        if result.get('rejected_filters') or not any(f.get('column')=='title' for f in result.get('applied_filters',[])):raise StructureError('BI не подтвердил фильтр филиала')
        qstart=dt.datetime.combine(day,dt.time()).strftime('%Y-%m-%d')
        start=result.get('from_dttm');end=result.get('to_dttm')
        def observed(v):
            if isinstance(v,(float,int)):return dt.datetime.fromtimestamp(v/1000,dt.timezone.utc).date()
            return dt.date.fromisoformat(str(v)[:10])
        if observed(start)!=day or observed(end)!=day+dt.timedelta(days=1):raise StructureError('BI не подтвердил дату')
        return p
    def uv(self,b,day):
        v=bi_percent(self._bi('uv',b,day),'УВ, % от общей выручки',b.title,day,'uv')
        return v/100 if v is not None else None
    def osa(self,b,day):
        v=bi_percent(self._bi('osa',b,day),'OSA "На 20:00"',b.title,day,'osa')
        return v/100 if v is not None else None
    def reasons(self,b,day):
        vals=bi_reasons(self._bi('reasons',b,day),'Списания %')
        out={k:v/100 for k,v in vals.items() if k!='raw_defect'}
        if 'marketing' in out or 'tasting' in out:out['marketing_tasting']=out.get('marketing',Decimal(0))+out.get('tasting',Decimal(0))
        # Unknown causes have no destination; keep existing cells unchanged.
        return out

class HTTPBI(BIReports):
    def __init__(self,client):
        super().__init__(None,client);client.ensure_authenticated()
        with client.opener.open('https://bi.lifemart.ru/login/accounting?next=/superset/dashboard/37/',timeout=90) as r:
            u=urllib.parse.urlsplit(r.geturl())
            if u.scheme!='https' or u.netloc!='bi.lifemart.ru' or not u.path.startswith('/superset/'):raise StructureError('BI не авторизован')
            html=r.read().decode()
        parser=BILinks();parser.feed(html);self.token=parser.csrf
        if not self.token:
            with client.opener.open('https://bi.lifemart.ru/api/v1/security/csrf_token/',timeout=30) as r:self.token=json.load(r)['result']
    def api(self,path,data=None):
        if not re.fullmatch(r'/api/v1/(?:chart/\d+|chart/data|dataset/\d+)',path) or (data is not None and path!='/api/v1/chart/data'):raise StructureError('Не разрешён запрос BI')
        req=urllib.request.Request('https://bi.lifemart.ru'+path,data=None if data is None else json.dumps(data).encode(),headers={'X-CSRFToken':self.token,'Referer':'https://bi.lifemart.ru/','Content-Type':'application/json'})
        deadline=time.monotonic()+180
        for attempt in range(2):
            try:
                with self.client.opener.open(req,timeout=min(90,max(1,deadline-time.monotonic()))) as r:
                    if urllib.parse.urlsplit(r.geturl()).netloc!='bi.lifemart.ru':raise StructureError('Ответ BI сменил адрес')
                    payload=json.load(r)
                if payload.get('errors'):raise StructureError('BI отклонил запрос')
                return payload
            except (TimeoutError,urllib.error.URLError):
                if attempt or time.monotonic()>=deadline:raise
