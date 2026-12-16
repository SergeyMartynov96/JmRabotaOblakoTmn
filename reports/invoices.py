import html
from decimal import Decimal
from metrics_lib.core import Report,StructureError,text,number
from lifemart.config import FOOD
from lifemart.rules import supplier

def capture_invoices(context,branch,day,destination,source):
    doc=Report();doc.feed(source);matches=[]
    import re
    if re.search(r'Waybill_page(?:=|%3D)[2-9]',source):raise StructureError('Неполный отчёт накладных')
    for _,table in doc.tables:
        for i,head in enumerate(table):
            h=[text(x) for x in head]
            if 'сумма с ндс' not in h:continue
            cols={k:h.index(k) for k in ('подразделение','подразделение получения товара','контрагент','дата и время приема товара','сумма без ндс','сумма ндс','сумма с ндс')}
            rows=[]
            for row in table[i+1:]:
                if len(row)<=max(cols.values()):continue
                dep=row[cols['подразделение получения товара']].strip() or row[cols['подразделение']].strip()
                if not dep:continue
                if text(dep)!=text(branch.title) or not row[cols['дата и время приема товара']].startswith(day.strftime('%d.%m.%Y')):raise StructureError('Накладная другого филиала или даты')
                if supplier(row[cols['контрагент']]) in FOOD:rows.append(row)
            matches.append((rows,cols))
    if len(matches)!=1:raise StructureError('Не распознаны накладные')
    rows,c=matches[0];moneycols=[c[k] for k in ('сумма без ндс','сумма ндс','сумма с ндс')]
    sums=[sum((number(r[j]) for r in rows),Decimal(0)) for j in moneycols]
    m=lambda x:format(x,',.2f').replace(',',' ').replace('.',',')
    headings=['Подразделение получения товара','Контрагент','Сумма без НДС','Сумма НДС','Сумма с НДС']
    last=[branch.title,rows[-1][c['контрагент']],*[rows[-1][j] for j in moneycols]] if rows else [branch.title,'Нет накладных','','','']
    cells=lambda vv:''.join('<td>'+html.escape(str(v))+'</td>' for v in vv)
    markup='<h2>Приходные накладные — '+html.escape(branch.name)+'</h2><p>'+day.strftime('%d.%m.%Y')+' · '+html.escape(branch.title)+'</p><table><thead><tr>'+''.join('<th>'+v+'</th>' for v in headings)+'</tr></thead><tbody><tr>'+cells(last)+'</tr><tr class="total">'+cells(['Итого','',*[m(v) for v in sums]])+'</tr></tbody></table>'
    page=context.new_page()
    try:
        page.set_viewport_size({'width':1500,'height':400})
        page.set_content('<html><meta charset="utf-8"><style>body{font:18px Arial;margin:20px;color:#18272c}table{border-collapse:collapse;width:100%}th,td{border:1px solid #fff;padding:14px;text-align:left}th{background:#58a3c7;color:white}td{background:#e3f0f3}.total td{background:#ffd0b0;font-weight:bold}p{color:#52606a}</style><body><main>'+markup+'</main></body></html>')
        page.locator('main').screenshot(path=str(destination))
    finally:page.close()
