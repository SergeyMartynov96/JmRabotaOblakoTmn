"""Only the two new stores; fill blank cells without changing SU or formatting."""
import argparse,datetime as dt,json,os,shutil,urllib.request
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from metrics_lib.core import a1,StructureError,value,money
from metrics_lib.io import RevenueSheet,csv_sheet,native_cell
from .config import BRANCHES,FOOD
from .rules import revenue_layout,supplier_layout,amount,percent,nonzero_reason,key
from .sources import Sources
TZ=ZoneInfo('Asia/Yekaterinburg')

def reporting_day():return dt.datetime.now(TZ).date()-dt.timedelta(days=1)
def guard(day):
    if day!=reporting_day():raise StructureError('Отчётная дата изменилась')
    expected=os.getenv('EXPECTED_RUN_DATE')
    if expected and expected!=dt.datetime.now(TZ).date().isoformat():raise StructureError('Запуск относится к другому дню')

def date_verified(book,gid,cell,day):
    kind,raw=native_cell(book,gid,cell)
    import re
    m=re.match(r'Date\((\d{4}),(\d{1,2}),(\d{1,2})(?:,|\))',str(raw))
    if kind not in ('date','datetime') or not m or dt.date(int(m[1]),int(m[2])+1,int(m[3]))!=day:raise StructureError('Полная дата назначения не совпала')

class Job:
    def __init__(self,stage,apply,sources=None):self.stage=stage;self.apply=apply;self.sources=sources or Sources();self.plans=[];self.errors=[];self.preserved=0;self.headers={}
    def plan(self,b,gid,rows,r,c,v,day,anchor):
        if value(rows,r,c).strip():self.preserved+=1;return
        if v is None or v=='—':return
        if gid==b.procurement_gid:hr=0
        else:
            base=(r//34)*34
            hr=base+13 if base+14<=r<=base+20 and c<7 else base+14 if base+15<=r<=base+21 and c>=10 else base+24 if base+25<=r<=base+31 and c>=10 else base+2
        if value(rows,hr,c).strip():self.headers[b.department,gid,r,c]=(hr,c,value(rows,hr,c).strip())
        self.plans.append((b,gid,r,c,str(v),day,anchor))
    def morning(self,b,day):
        print(b.name+': проверка показателей',flush=True)
        rows=csv_sheet(b.book,b.revenue_gid);r,h,targets,reasons=revenue_layout(rows,day)
        date_verified(b.book,b.revenue_gid,a1(r,0),day)
        for kind,cells in targets.items():
            pending=[(rr,c) for rr,c in cells if not value(rows,rr,c).strip()];self.preserved+=len(cells)-len(pending)
            if not pending:continue
            try:
                print(b.name+': чтение '+kind,flush=True)
                val=self.sources.read(kind,b,day)
                literal=percent(val) if val is not None and kind in ('uv','osa') else amount(val) if val is not None and val!='—' else None
                for rr,c in pending:self.plan(b,b.revenue_gid,rows,rr,c,literal,day,(r,0))
            except Exception as e:self.errors.append((b.name,kind,type(e).__name__))
        pending={k:cells for k,cells in reasons.items() if any(not value(rows,rr,c).strip() for rr,c in cells)}
        if pending:
            try:
                print(b.name+': чтение причин BI',flush=True)
                values=self.sources.read('reasons',b,day)
                for name,cells in pending.items():
                    if name not in values or not nonzero_reason(values[name]):continue
                    for rr,c in cells:self.plan(b,b.revenue_gid,rows,rr,c,percent(values[name]),day,(r,0))
            except Exception as e:self.errors.append((b.name,'reasons',type(e).__name__))
        self.procurement(b,day,rows)
    def procurement(self,b,day,rows=None):
        supp=csv_sheet(b.book,b.procurement_gid);days=[day+dt.timedelta(days=i) for i in range(3)]
        pending=[]
        for date in days:
            try:
                sr,cols=supplier_layout(supp,date);date_verified(b.book,b.procurement_gid,a1(sr,1),date)
                missing={name:c for name,c in cols.items() if not value(supp,sr,c).strip()}
                if missing:pending.append((date,sr,cols,missing))
            except StructureError:
                # No future date is not a failure; yesterday is mandatory.
                if date==day:raise
        amounts={}
        if pending:
            print(b.name+': чтение заявок для '+str(len(pending))+' дат',flush=True)
            amounts=self.sources.orders(b,[x[0] for x in pending],wanted={(date,name) for date,_,_,missing in pending for name in missing})
        for date,sr,cols,missing in pending:
            for name,c in missing.items():
                n=amounts.get((date,name))
                if n is not None and n>0:self.plan(b,b.procurement_gid,supp,sr,c,amount(n),date,(sr,1))
        if rows is None:return
        for date in days:
            try:
                rr,_,_,_=revenue_layout(rows,date)
                if value(rows,rr,9).strip():self.preserved+=1;continue
                sr,cols=supplier_layout(supp,date)
                items=[]
                for name,c in cols.items():
                    if name not in FOOD:continue
                    from metrics_lib.core import number
                    raw=value(supp,sr,c)
                    if raw.strip():items.append(number(raw))
                    elif (date,name) in amounts:items.append(number(amount(amounts[date,name])))
                if items:
                    date_verified(b.book,b.revenue_gid,a1(rr,0),date)
                    self.plan(b,b.revenue_gid,rows,rr,9,amount(sum(items)),date,(rr,0))
            except StructureError:
                if date==day:raise
    def execute(self,browser,day):
        written=0;editors={}
        try:
            for b,gid,r,c,v,date,anchor in self.plans:
                guard(day)
                if (b.department,gid) not in editors:
                    dest=SimpleNamespace(name=b.name,book=b.book,revenue_gid=gid)
                    editors[b.department,gid]=RevenueSheet(browser,dest,day)
                sheet=editors[b.department,gid];ac=a1(*anchor)
                date_verified(b.book,gid,ac,date)
                sheet.anchors={ac:sheet.anchor_value(ac)}
                header=self.headers.get((b.department,gid,r,c))
                if header:
                    hr,hc,expected=header;ha=a1(hr,hc);observed=sheet.anchor_value(ha)
                    if key(observed[1])!=key(expected):raise StructureError('Столбец назначения изменился')
                    sheet.anchors[ha]=observed
                cell=a1(r,c);sheet.allowed={cell}
                if sheet.put_blank(cell,v):written+=1
                else:self.preserved+=1
        finally:
            for sheet in editors.values():sheet.page.close()
        return written

def notify(result):
    from .telegram import BotClient,decrypt_recipient
    token=os.getenv('TELEGRAM_BOT_TOKEN');bot=BotClient(token);me=bot.identity()
    chat=decrypt_recipient(token,me['id'],json.loads(Path(__file__).with_name('owner.enc.json').read_text()))
    stage='07:00 — утреннее заполнение' if result['stage']=='morning' else '16:00 — поставщики'
    labels={'revenue':'выручка','writeoff':'списания','uv':'УВ','osa':'OSA 20:00','invoices':'накладные','reasons':'причины списаний','layout/source':'дата или источник'}
    failures={'TimeoutError':'источник не ответил вовремя','URLError':'ошибка сети','HTTPError':'ошибка доступа к источнику','StructureError':'не пройдена проверка данных'}
    text=('✅' if not result['errors'] else '⚠️')+' ПиС5 и Р141\n'+stage+'\n'
    if result['errors']:text+='Не завершено: '+', '.join(b+' / '+labels.get(k,k)+' — '+failures.get(e,'ошибка обработки') for b,k,e in result['errors'])
    else:text+='Заполнение завершено. Заполненные ячейки сохранены.'
    run=os.getenv('GITHUB_SERVER_URL','https://github.com')+'/'+os.getenv('GITHUB_REPOSITORY','')+'/actions/runs/'+os.getenv('GITHUB_RUN_ID','')
    text+='\n'+run
    message=bot.api('sendMessage',{'chat_id':chat,'text':text,'disable_web_page_preview':True})
    if message.get('chat',{}).get('id')!=chat or message.get('chat',{}).get('type')!='private' or not message.get('message_id'):raise StructureError('Telegram не подтвердил получателя')

def main():
    p=argparse.ArgumentParser();p.add_argument('--stage',choices=['morning','suppliers'],default='morning');p.add_argument('--apply',action='store_true');args=p.parse_args()
    day=reporting_day();guard(day);job=Job(args.stage,args.apply);written=0
    for b in BRANCHES:
        try:
            if args.stage=='morning':job.morning(b,day)
            else:job.procurement(b,day)
        except Exception as e:job.errors.append((b.name,'layout/source',type(e).__name__))
    if args.apply and job.plans:
        from playwright.sync_api import sync_playwright
        try:
            with sync_playwright() as pw:
                browser=pw.chromium.launch(headless=True,executable_path=shutil.which('google-chrome'))
                try:written=job.execute(browser,day)
                finally:browser.close()
        except Exception as e:job.errors.append(('ПиС5/Р141','запись',type(e).__name__))
    result={'date':day.isoformat(),'stage':args.stage,'apply':args.apply,'planned':len(job.plans),'written':written,'preserved':job.preserved,'errors':job.errors}
    if args.apply:
        try:notify(result)
        except Exception as e:job.errors.append(('владелец','Telegram',type(e).__name__))
    Path('run-result.json').write_text(json.dumps(result,ensure_ascii=False))
    print(json.dumps(result,ensure_ascii=False))
    return 1 if job.errors else 0
if __name__=='__main__':raise SystemExit(main())
