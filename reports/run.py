import argparse,datetime as dt,json,os,shutil,tempfile,urllib.request,zipfile,io,time
from pathlib import Path
from zoneinfo import ZoneInfo
from metrics_lib.core import StructureError
from metrics_lib.session import ReportSUReports
from metrics_lib.extended_core import bi_rows,percentage_points
from lifemart.config import BRANCHES
from lifemart.run import reporting_day,guard
from lifemart.sources import Sources
from lifemart.telegram import BotClient,decrypt_recipient,send_album
from .catalog import CHARTS,ReportCharts
from .core import weekly_period,OSA_METRICS
from .render import active_page,capture_chart,compose
from .session import report_bi
from .sheets import preflight_week,capture_week
from .invoices import capture_invoices

def bot_owner():
    bot=BotClient(os.getenv('TELEGRAM_BOT_TOKEN'));me=bot.identity()
    owner=decrypt_recipient(bot._token,me['id'],json.loads(Path(__file__).parents[1].joinpath('lifemart/owner.enc.json').read_text()))
    return bot,owner

def status(ok,errors=None):
    bot,owner=bot_owner()
    text=('✅' if ok else '⚠️')+' ПиС5 и Р141\n08:00 — утренние отчёты\n'+('Оба полных отчёта отправлены.' if ok else 'Отчёты не завершены: '+str(errors or 'не получено подтверждение'))
    message=bot.api('sendMessage',{'chat_id':owner,'text':text,'disable_web_page_preview':True})
    if message.get('chat',{}).get('id')!=owner or not message.get('message_id'):raise StructureError('Нет подтверждения уведомления')

def completed_morning(day):
    token=os.getenv('GH_TOKEN');repo=os.getenv('GITHUB_REPOSITORY')
    if not token or not repo:raise StructureError('Нет доступа к подтверждению утра')
    class ArtifactRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,request,fp,code,msg,headers,newurl):
            redirected=super().redirect_request(request,fp,code,msg,headers,newurl)
            from urllib.parse import urlsplit
            if redirected and urlsplit(newurl).hostname!='api.github.com':redirected.remove_header('Authorization')
            return redirected
    opener=urllib.request.build_opener(ArtifactRedirect())
    def get(path):
        request=urllib.request.Request('https://api.github.com/repos/'+repo+path,headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json'})
        with opener.open(request,timeout=30) as r:return r.read()
    runs=json.loads(get('/actions/workflows/fill.yml/runs?status=success&per_page=30'))['workflow_runs']
    for run in runs:
        created=dt.datetime.fromisoformat(run['created_at'].replace('Z','+00:00')).astimezone(ZoneInfo('Asia/Yekaterinburg')).date()
        if created!=day+dt.timedelta(days=1):continue
        artifacts=json.loads(get('/actions/runs/'+str(run['id'])+'/artifacts'))['artifacts']
        for a in artifacts:
            if not a['name'].startswith('fill-receipt-') or a['expired']:continue
            # GitHub's authenticated artifact endpoint redirects to its signed storage URL.
            raw=get('/actions/artifacts/'+str(a['id'])+'/zip')
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                receipt=json.loads(z.read('run-result.json'))
            if receipt.get('date')==day.isoformat() and receipt.get('stage')=='morning' and receipt.get('apply') is True and not receipt.get('errors'):return True
    return False

def osa_values(payload,day):
    rows=[r for r in bi_rows(payload) if dt.datetime.fromtimestamp(r['__timestamp']/1000,dt.timezone.utc).date()==day]
    if len(rows)!=1:raise StructureError('Не найдена вчерашняя OSA')
    vals=[percentage_points(rows[0].get(m)) for m in OSA_METRICS]
    if any(v is None or not 0<=v<=100 for v in vals):raise StructureError('Некорректная OSA')
    return vals

def caption(branch,osa):
    return branch.name+'\n1. Приходные накладные\n2. Списания по причинам\n3. Топ списаний шт/руб\n4. %УИ2 по неделе\n5. УВ по позициям\n6. УВ по стоп-статусу\n7. OSA 11:00 '+format(osa[0],'.1f').replace('.',',')+'%\n8. OSA 20:00 '+format(osa[1],'.1f').replace('.',',')+'%'

def collect(browser,bi,charts,sources,b,day,folder):
    folder.mkdir();start,end=weekly_period(day+dt.timedelta(days=1));panels={};audit={}
    for kind in CHARTS:
        guard(day);active_page(bi);print(b.name+': '+kind,flush=True)
        left,right=(day,day+dt.timedelta(days=1)) if kind in ('reasons','top_qty','top_rub') else (start,end)
        form,payload=charts.read_stop(b,left,right) if kind=='uv_stop' else charts.read(kind,b,left,right)
        size=(1800,950) if kind=='uv_dishes' else (1800,460) if kind=='uv_stop' else (880,420)
        path=folder/(kind+'.png');capture_chart(bi,form,payload,path,*size);panels[kind]=(CHARTS[kind][1],path);audit[kind]=payload
    osa=osa_values(audit['osa_food_japan'],day);images=[folder/(str(i)+'.png') for i in range(8)]
    capture_week(bi.context,b,day,images[0]);active_page(bi)
    capture_invoices(bi.context,b,day,images[1],sources.invoice_source(b,day));active_page(bi)
    groups=[(['reasons'],1,700,None),(['top_qty','top_rub'],2,1800,None),(['ui2_days','ui2'],2,1800,None),(['uv_dishes'],1,1800,None),(['uv_stop'],1,1800,None),(['osa_all','osa_food_japan','osa_food','osa_japan'],2,1800,'Динамика OSA по матрице магазина')]
    for index,(kinds,columns,width,title) in enumerate(groups,2):compose(browser,[panels[k] for k in kinds],images[index],columns=columns,width=width,heading=title)
    return images,caption(b,osa)

def validate_images(images):
    from PIL import Image
    if len(images)!=8:raise StructureError('Неполный комплект отчёта')
    for p in images:
        if p.stat().st_size>10_000_000:raise StructureError('Слишком большое изображение')
        with Image.open(p) as im:
            w,h=im.size
            if im.format!='PNG' or w+h>10000 or min(w,h)<=0 or max(w,h)/min(w,h)>20:raise StructureError('Недопустимый формат отчёта')
            im.verify()

def main():
    p=argparse.ArgumentParser();p.add_argument('--deliver',action='store_true');p.add_argument('--failure-only',action='store_true');args=p.parse_args()
    receipt=Path('report-result.json');day=reporting_day();guard(day)
    if args.failure_only:
        if not receipt.exists():status(False,'сборка остановилась на техническом этапе')
        return 0
    accepted=[];stage='проверка готовности';result={'date':day.isoformat(),'accepted':accepted,'errors':[]}
    try:
        if args.deliver and not completed_morning(day):raise StructureError('Нет подтверждения успешного утреннего заполнения')
        for b in BRANCHES:preflight_week(b,day)
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw,tempfile.TemporaryDirectory() as temp:
            browser=pw.chromium.launch(headless=True,executable_path=shutil.which('google-chrome'))
            try:
                client=ReportSUReports();bi=report_bi(browser,client);bi.authenticate();charts=ReportCharts(bi);sources=Sources();sources.client=client;collected=[]
                for b in BRANCHES:
                    stage=b.name+' — сборка';images,text=collect(browser,bi,charts,sources,b,day,Path(temp)/str(b.department));validate_images(images);collected.append((b,images,text))
                if args.deliver:
                    bot,owner=bot_owner()
                    for b,images,text in collected:
                        guard(day);stage=b.name+' — отправка';send_album(bot,owner,images,text);accepted.append(b.name)
                        receipt.write_text(json.dumps(result,ensure_ascii=False));print(b.name+': album accepted, images=8',flush=True)
            finally:browser.close()
        if args.deliver:status(True)
    except Exception as exc:
        result['errors']=[{'stage':stage,'type':type(exc).__name__}]
        if isinstance(exc,StructureError):result['errors'][0]['reason']=str(exc)
        if args.deliver:
            try:status(False,stage+'; успешно: '+(', '.join(accepted) or 'нет'))
            except Exception:result['notification_failed']=True
    receipt.write_text(json.dumps(result,ensure_ascii=False));print(json.dumps(result,ensure_ascii=False))
    return 1 if result['errors'] else 0
if __name__=='__main__':raise SystemExit(main())
