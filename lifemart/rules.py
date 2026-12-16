import datetime as dt,re
from decimal import Decimal,ROUND_HALF_UP
from metrics_lib.core import StructureError,date_matches,value,a1
from .config import SUPPLIERS,REASONS

def key(s):return re.sub(r'[^а-яa-z0-9]','',str(s).casefold().replace('ё','е'))
def supplier(s):
    s=re.sub(r'\s*\((?:РЦ|ППСВ)\)','',s)
    found=[k for k,aliases in SUPPLIERS.items() if key(s) in {key(k),*(key(v) for v in aliases)}]
    if len(found)>1:raise StructureError('Неоднозначный поставщик')
    return found[0] if found else None

def amount(n):return format(Decimal(str(n)).quantize(Decimal(1),rounding=ROUND_HALF_UP),'f')
def percent(n):return format(Decimal(str(n))*100,'.8f').replace('.',',')+'%'
def blank(v):return v is None or v==''
def nonzero_reason(n):return Decimal(str(n)).quantize(Decimal('.0001'),rounding=ROUND_HALF_UP)!=0

def revenue_layout(rows,day):
    found=[]
    for h,row in enumerate(rows):
        if [key(value(rows,h,c)) for c in (2,3,5,6,9,12)]!=['выручка','списания','ув','osa2000','закупфакт','понакладным']:continue
        for r in range(h+1,min(h+8,len(rows))):
            if date_matches(value(rows,r,0),day,allow_short=True):found.append((r,h))
    if len(found)!=1:raise StructureError('Нет единственной недели назначения')
    r,h=found[0];b=h-2
    targets={'revenue':[(r,2)],'writeoff':[(r,3)],'uv':[(r,5)],'osa':[(r,6)],'invoices':[(r,12)]}
    reasons={}
    # Read the actual reason headers, never require absent categories or TOP columns.
    for hr in (b+14,b+24):
        if not date_matches(value(rows,hr+1+day.weekday(),9),day,allow_short=True):raise StructureError('Дата причин не совпала')
        for c in range(10,16):
            k=REASONS.get(key(value(rows,hr,c)))
            if k:reasons.setdefault(k,[]).append((hr+1+day.weekday(),c))
    # Revenue comparison columns carry independent weekly headers, not fixed offsets.
    for c in range(2,7):
        label=value(rows,b+13,c)
        m=re.fullmatch(r'(\d{2})\.(\d{2})-(\d{2})\.(\d{2})',label.strip())
        if not m:continue
        start=dt.date(day.year,int(m[2]),int(m[1]))
        if start<=day<=start+dt.timedelta(days=6):targets['revenue'].append((b+14+day.weekday(),c))
    if len(targets['revenue'])!=2:raise StructureError('Не найдено сравнение выручки')
    return r,h,targets,reasons

def supplier_layout(rows,day):
    if [key(value(rows,0,c)) for c in (0,1)]!=['деньнедели','дата']:raise StructureError('Шапка поставщиков изменилась')
    dates=[r for r in range(4,len(rows)) if date_matches(value(rows,r,1),day)]
    if len(dates)!=1:raise StructureError('Дата поставщиков отсутствует или повторяется')
    cols={}
    for c,label in enumerate(rows[0]):
        k=supplier(label)
        if k:
            if k in cols:raise StructureError('Два столбца одного поставщика')
            cols[k]=c
    return dates[0],cols
