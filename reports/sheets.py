import urllib.parse
from PIL import ImageChops
import pypdfium2 as pdfium
from metrics_lib.core import StructureError,a1,value,number
from metrics_lib.io import csv_sheet
from lifemart.rules import revenue_layout
from lifemart.run import date_verified
from .http import report_get

def preflight_week(branch,day):
    rows=csv_sheet(branch.book,branch.revenue_gid);row,h,targets,_=revenue_layout(rows,day)
    date_verified(branch.book,branch.revenue_gid,a1(row,0),day)
    required=[(row,c) for c in (2,3,5,6,9,12)]+targets['revenue'][1:]
    for r,c in required:
        try:number(value(rows,r,c))
        except StructureError:raise StructureError('Утренняя таблица не заполнена: '+a1(r,c)) from None
    return h-2

def capture_week(context,branch,day,destination):
    b=preflight_week(branch,day)
    params={'format':'pdf','gid':branch.revenue_gid,'r1':b+1,'r2':b+33,'c1':0,'c2':16,
        'size':'A3','portrait':'false','scale':'4','gridlines':'true','sheetnames':'false','printtitle':'false',
        'pagenum':'UNDEFINED','top_margin':.15,'bottom_margin':.15,'left_margin':.15,'right_margin':.15}
    response=report_get(context,f'https://docs.google.com/spreadsheets/d/{branch.book}/export?'+urllib.parse.urlencode(params));data=response.body()
    if not data.startswith(b'%PDF'):raise StructureError('Не получен PDF общей таблицы')
    pdf=pdfium.PdfDocument(data)
    try:
        if len(pdf)!=1:raise StructureError('Общая таблица разбилась на страницы')
        page=pdf[0]
        try:image=page.render(scale=2).to_pil().convert('RGB')
        finally:page.close()
        bbox=ImageChops.invert(image).convert('L').point(lambda v:255 if v>30 else 0).getbbox()
        if not bbox:raise StructureError('Пустой снимок общей таблицы')
        image.crop((max(0,bbox[0]-8),max(0,bbox[1]-8),min(image.width,bbox[2]+8),min(image.height,bbox[3]+8))).save(destination)
    finally:pdf.close()
