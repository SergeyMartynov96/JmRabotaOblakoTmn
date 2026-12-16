"""Pure parsers and target discovery, independent of purchase automation."""
import datetime as dt
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html.parser import HTMLParser
import re
DASH = '—'
MONTHS = ('январь', 'февраль', 'март', 'апрель', 'май', 'июнь', 'июль', 'август', 'сентябрь', 'октябрь', 'ноябрь', 'декабрь')

class StructureError(RuntimeError):
    pass

def text(value):
    return re.sub('\\s+', ' ', str(value)).strip().casefold().replace('ё', 'е')

def number(value):
    try:
        result = Decimal(re.sub('[\\s%₽]', '', str(value)).replace(',', '.'))
    except InvalidOperation:
        raise StructureError('Expected numeric report value') from None
    if not result.is_finite():
        raise StructureError('Non-finite report value')
    return result

def money(value):
    return str(number(value).quantize(Decimal('1'), rounding=ROUND_HALF_UP))

def same_cell_value(actual, expected):
    """Compare numeric values without accepting malformed percent strings as numbers."""
    actual = str(actual).strip()
    expected = str(expected).strip()
    if actual == expected:
        return True

    def parsed(raw):
        raw = re.sub('\\s', '', raw)
        if not re.fullmatch('[+-]?\\d+(?:[.,]\\d+)?%?', raw):
            return None
        percent = raw.endswith('%')
        n = Decimal(raw.rstrip('%').replace(',', '.'))
        return n / 100 if percent else n
    a, b = (parsed(actual), parsed(expected))
    if a is None or b is None:
        return False
    if '%' not in expected and '%' in actual:
        return False
    return a == b

def value(rows, r, c):
    return rows[r][c].strip() if 0 <= r < len(rows) and 0 <= c < len(rows[r]) else ''

def date_matches(raw, day, allow_short=False):
    raw = str(raw).strip()
    if raw in (day.strftime('%d.%m.%Y'), day.isoformat()):
        return True
    return allow_short and raw in (day.strftime('%d.%m'), f'{day.day}.{day.month:02}')

def a1(r, c):
    col = ''
    c += 1
    while c:
        c, digit = divmod(c - 1, 26)
        col = chr(65 + digit) + col
    return col + str(r + 1)

class Report(HTMLParser):
    """Keep tables and department headings separate to avoid mixing branch totals."""

    def __init__(self):
        super().__init__()
        self.tables = []
        self.heading = ''
        self.heading_parts = None
        self.depth = 0
        self.rows = []
        self.row = None
        self.cell = None
        self.texts = []

    def handle_starttag(self, tag, attrs):
        if tag in ('h1', 'h2', 'h3', 'h4', 'h5'):
            self.heading_parts = []
        if tag == 'table':
            self.depth += 1
            if self.depth == 1:
                self.rows = []
        if tag == 'tr' and self.depth == 1:
            self.row = []
        if tag in ('td', 'th') and self.depth == 1:
            self.cell = []

    def handle_data(self, data):
        if data.strip():
            self.texts.append(data.strip())
            if self.heading_parts is not None:
                self.heading_parts.append(data.strip())
            if self.cell is not None:
                self.cell.append(data.strip())

    def handle_endtag(self, tag):
        if tag in ('h1', 'h2', 'h3', 'h4', 'h5') and self.heading_parts is not None:
            self.heading = ' '.join(self.heading_parts)
            self.heading_parts = None
        if tag in ('td', 'th') and self.cell is not None:
            if self.row is not None:
                self.row.append(' '.join(self.cell))
            self.cell = None
        if tag == 'tr' and self.depth == 1 and (self.row is not None):
            self.rows.append(self.row)
            self.row = None
        if tag == 'table':
            if self.depth == 1:
                self.tables.append((self.heading, self.rows))
            self.depth = max(0, self.depth - 1)

def revenue_report(html, title, day=None):
    doc = Report()
    doc.feed(html)
    results = []
    for heading, rows in doc.tables:
        if text(heading) != text(title):
            continue
        if day is not None and (not any((day.strftime('%d.%m.%Y') in ' '.join(row) for row in rows[:2]))):
            raise StructureError('Revenue report date mismatch')
        if not any((row and text(row[-1]) == 'итоги:' for row in rows[:2])):
            raise StructureError('Revenue totals column missing')
        for row in rows:
            if row and text(row[0]) == 'итоговая выручка':
                results.append(money(row[-1]))
    if len(results) > 1:
        raise StructureError('Duplicate revenue total')
    return results[0] if results else DASH

def writeoff_report(html, title, day):
    if re.search('WriteOffAct_page(?:=|%3D)[2-9]', html):
        raise StructureError('Writeoff report paginated; partial total forbidden')
    doc = Report()
    doc.feed(html)
    found = []
    recognized = False
    for heading, rows in doc.tables:
        headers = [(i, row) for i, row in enumerate(rows) if any((text(v) == 'себестоимость' for v in row))]
        for hi, header in headers:
            recognized = True
            cost = next((i for i, v in enumerate(header) if text(v) == 'себестоимость'))
            dep = next((i for i, v in enumerate(header) if text(v) == 'подразделение'), None)
            if dep is None:
                raise StructureError('Writeoff department column missing')
            totals = []
            for row in rows[hi + 1:]:
                if len(row) > dep and row[dep].strip():
                    if text(row[dep]) != text(title):
                        raise StructureError('Foreign writeoff department')
                    if not date_matches(row[0], day):
                        raise StructureError('Foreign writeoff date')
                    totals.append(number(row[cost]))
            if totals:
                found.append(money(sum(totals)))
    if not recognized:
        raise StructureError('Writeoff table structure missing')
    if len(found) > 1:
        raise StructureError('Duplicate writeoff tables')
    return found[0] if found else DASH
