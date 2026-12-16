"""Narrow network adapters. SU report generation is read-only."""
import csv
import datetime as dt
import http.cookiejar
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
import urllib.error
from .core import StructureError, MONTHS, same_cell_value
SU = 'https://su.lifemart.ru'
REVENUE = '/receipts/receiptsGeneral/ajax_report'
WRITEOFF = '/turnover/writeOffAct/report'

def get(url, timeout=45):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read().decode('utf-8-sig')

def native_cell(book, gid, cell):
    """Read one unformatted public Sheets cell, preserving the date's full year."""
    params = {'gid': str(gid), 'range': cell, 'headers': '0', 'tqx': 'out:json', 'cachebust': str(time.time_ns())}
    raw = get(f'https://docs.google.com/spreadsheets/d/{book}/gviz/tq?' + urllib.parse.urlencode(params), timeout=20)
    try:
        result = json.loads(raw[raw.index('{'):raw.rindex('}') + 1])
        if result.get('status') != 'ok':
            raise ValueError()
        table = result['table']
        cols = table['cols']
        rows = table['rows']
        if len(cols) != 1 or len(rows) > 1:
            raise ValueError()
        data = (rows[0].get('c') or [None])[0] if rows else None
        return (cols[0]['type'], data.get('v') if isinstance(data, dict) else None)
    except (ValueError, KeyError, IndexError, TypeError):
        raise StructureError('Sheets native cell unavailable (' + cell + ')') from None

def csv_sheet(book, gid):
    raw = get(f'https://docs.google.com/spreadsheets/d/{book}/export?format=csv&gid={gid}&cachebust={time.time_ns()}')
    if raw.lstrip().startswith('<'):
        raise StructureError('Sheet CSV unavailable')
    return list(csv.reader(io.StringIO(raw)))

class SUReports:

    def __init__(self):
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.revenue_cache = {}
        self._authenticated = False
        self._login_error = None

    def request(self, path, data=None):
        if urllib.parse.urlsplit(path).path not in ('/', '/site/login', REVENUE, WRITEOFF, '/handbook/biSupersetSettings/index', '/turnover/waybill/report', '/turnover/waybill/contractorAutocomplete'):
            raise ValueError('Only metrics read endpoints allowed')
        if data is not None and urllib.parse.urlsplit(path).path not in ('/site/login', REVENUE):
            raise ValueError('Only login and revenue report POST allowed')
        encoded = urllib.parse.urlencode(data, doseq=True).encode() if data is not None else None
        fast = urllib.parse.urlsplit(path).path in ('/', '/site/login')
        report = urllib.parse.urlsplit(path).path in (REVENUE, WRITEOFF, '/turnover/waybill/report')
        attempts = 3 if fast or report else 1
        report_budget = 660 if path == REVENUE else 180
        report_socket = 600 if path == REVENUE else 45
        deadline = time.monotonic() + report_budget if report else None
        for attempt in range(attempts):
            try:
                remaining = deadline - time.monotonic() if report else None
                if report and remaining <= 0:
                    raise TimeoutError('SU report deadline exceeded')
                with self.opener.open(SU + path, encoded, timeout=min(report_socket, remaining) if report else 35 if fast else 180 if urllib.parse.urlsplit(path).path == '/handbook/biSupersetSettings/index' else 120) as response:
                    if report:
                        chunks = []
                        while time.monotonic() < deadline:
                            chunk = response.read1(65536)
                            if not chunk:
                                break
                            chunks.append(chunk)
                        else:
                            raise TimeoutError('SU report deadline exceeded')
                        result = b''.join(chunks).decode()
                    else:
                        result = response.read().decode()
                break
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or attempt + 1 == attempts:
                    raise
            except (TimeoutError, urllib.error.URLError):
                if attempt + 1 == attempts:
                    raise
            print('Retrying a transient SU authentication/menu read failure', flush=True)
        if path != '/site/login' and 'LoginForm[password]' in result:
            raise StructureError('SU session expired')
        return result

    def login(self):
        username = os.getenv('LIFEMART_LOGIN')
        password = os.getenv('LIFEMART_PASSWORD')
        if not (username and password):
            raise StructureError('LIFEMART_LOGIN and LIFEMART_PASSWORD must be configured in GitHub Actions Secrets')
        if os.getenv('GITHUB_ACTIONS') == 'true':
            for item in (username, password):
                print('::add-mask::' + item.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A'), flush=True)
        self.request('/')
        html = self.request('/site/login', {'LoginForm[username]': username, 'LoginForm[password]': password, 'yt0': 'Войти'})
        if 'LoginForm[password]' in html:
            raise StructureError('SU login failed')
        self._authenticated = True

    def ensure_authenticated(self):
        if self._authenticated:
            return
        if self._login_error is not None:
            raise self._login_error
        try:
            self.login()
            self._authenticated = True
        except Exception as exc:
            self._login_error = exc
            raise

    def adopt_browser_session(self, context, *, verified=False):
        """Reuse only the same account's server-verified SU browser cookies in memory."""
        if not verified:
            raise StructureError('Unverified browser session cannot authorize SU reports')
        cookies = context.cookies(SU)
        if not cookies:
            raise StructureError('Verified browser has no SU session cookies')
        jar = http.cookiejar.CookieJar()
        for c in cookies:
            expiry = c.get('expires', -1)
            expiry = int(expiry) if expiry is not None and expiry > 0 else None
            jar.set_cookie(http.cookiejar.Cookie(0, c['name'], c['value'], None, False, c['domain'], c['domain'].startswith('.'), c['domain'].startswith('.'), c.get('path', '/'), True, c.get('secure', False), expiry, expiry is None, None, None, {}, False))
        handlers = [h for h in self.opener.handlers if hasattr(h, 'cookiejar')]
        if len(handlers) != 1:
            raise StructureError('SU cookie transport unavailable')
        handlers[0].cookiejar = jar
        self._authenticated = True
        self._login_error = None
        self.report_context = context
        if hasattr(self, 'login_deadline'):
            self.login_deadline = None
        print('SU: HTTP reports reuse the verified browser session', flush=True)

    def browser_writeoff(self, path):
        from playwright.sync_api import TimeoutError as BrowserTimeout
        from .extended_io import browser_transport_failure
        if urllib.parse.urlsplit(path).path != WRITEOFF:
            raise StructureError('Unapproved browser report')
        deadline = time.monotonic() + 180
        for attempt in range(2):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ConnectionError('Writeoff read deadline exhausted')
            try:
                response = self.report_context.request.get(SU + path, timeout=max(1, int(min(90, remaining) * 1000)))
                if response.status in (429, 500, 502, 503, 504):
                    raise ConnectionError('Temporary writeoff server response')
                if response.status != 200:
                    raise StructureError('Writeoff report HTTP ' + str(response.status))
                observed = urllib.parse.urlsplit(response.url)
                if (observed.scheme, observed.netloc, observed.path) != ('https', 'su.lifemart.ru', WRITEOFF):
                    raise StructureError('Writeoff response left approved endpoint')
                html = response.text()
                if 'LoginForm[password]' in html:
                    raise StructureError('Writeoff session expired')
                return html
            except Exception as exc:
                failure = browser_transport_failure(exc)
                if not isinstance(failure, (TimeoutError, BrowserTimeout, ConnectionError)):
                    raise
                if attempt:
                    raise ConnectionError('Writeoff browser transport unavailable') from None
                print('SU: retrying the same writeoff read within three minutes', flush=True)

    def writeoff(self, branch, day):
        self.ensure_authenticated()
        params = {'WriteOffAct[create_date_from]': day.strftime('%d.%m.%Y'), 'WriteOffAct[create_date_to]': day.strftime('%d.%m.%Y'), 'WriteOffAct[search_project_id]': '2', 'WriteOffAct[department_id][]': [str(branch.department)], 'yt6': 'Сформировать'}
        path = WRITEOFF + '?' + urllib.parse.urlencode(params, doseq=True)
        if getattr(self, 'report_context', None) is not None:
            return self.browser_writeoff(path)
        return self.request(path)

class RevenueSheet:
    """Can edit only the configured revenue tab and cells explicitly allowed by runner."""

    def __init__(self, browser, branch, day):
        self.branch = branch
        self.day = day
        self.allowed = set()
        self.anchors = {}
        from playwright.sync_api import TimeoutError as BrowserTimeout
        deadline = time.monotonic() + 180
        for attempt in range(2):
            self.page = browser.new_page()
            try:
                self.page.context.grant_permissions(['clipboard-read', 'clipboard-write'], origin='https://docs.google.com')
                self.page.bring_to_front()
                remaining = lambda: max(1, int((deadline - time.monotonic()) * 1000))
                self.page.goto(f'https://docs.google.com/spreadsheets/d/{branch.book}/edit?gid={branch.revenue_gid}', wait_until='domcontentloaded', timeout=min(60000, remaining()))
                self.page.locator('#t-name-box').wait_for(timeout=min(45000, remaining()))
                return
            except (BrowserTimeout, TimeoutError):
                self.page.close()
                if attempt or time.monotonic() >= deadline:
                    raise
                print(branch.name + ': retrying incomplete Sheets editor opening before any writes', flush=True)
            except Exception:
                self.page.close()
                raise

    def refresh(self):
        return csv_sheet(self.branch.book, self.branch.revenue_gid)

    def select(self, cell):
        self.page.bring_to_front()
        box = self.page.locator('#t-name-box')
        box.fill(cell)
        box.press('Enter')
        self.page.wait_for_timeout(300)
        if box.input_value().upper() != cell.upper():
            raise StructureError('Cell selection mismatch')

    def formula(self, cell):
        self.select(cell)
        bar = self.page.locator('#t-formula-bar-input')
        result = bar.inner_text().strip()
        self.page.wait_for_timeout(150)
        if result != bar.inner_text().strip():
            raise StructureError('Unstable cell selection')
        return result

    def stable_formula(self, cell):
        first = self.formula(cell)
        self.page.wait_for_timeout(250)
        second = self.formula(cell)
        if first == second:
            return self._confirm_selection(cell, second)
        self.page.wait_for_timeout(250)
        third = self.formula(cell)
        if second != third:
            raise StructureError('Unstable revenue anchor ' + cell)
        return self._confirm_selection(cell, third)

    def _confirm_selection(self, cell, formula):
        _, raw = native_cell(self.branch.book, self.branch.revenue_gid, cell)
        native_blank = raw is None or raw == ''
        if not native_blank:
            return formula or str(raw)
        if not formula:
            return formula
        self.page.keyboard.press('Escape')
        self.select('ZZ1' if cell.upper() != 'ZZ1' else 'ZY1')
        for _ in range(5):
            actual = self.formula(cell)
            if actual.startswith('='):
                return self._reload_selection(cell)
            if native_blank and (not actual) or (not native_blank and actual and (same_cell_value(actual, str(raw)) or same_cell_value(str(raw), actual))):
                return actual
            self.page.wait_for_timeout(300)
        return self._reload_selection(cell)

    def _reload_selection(self, cell):
        self.page.reload(wait_until='domcontentloaded', timeout=60000)
        self.page.locator('#t-name-box').wait_for(timeout=45000)
        self.select(cell)
        self.page.wait_for_timeout(1000)
        first = self.formula(cell)
        self.page.wait_for_timeout(500)
        second = self.formula(cell)
        if first != second:
            raise StructureError('Unstable cell after reload (' + cell + ')')
        return second

    def cell_has_content(self, cell):
        if self.stable_formula(cell):
            return True
        _, raw = native_cell(self.branch.book, self.branch.revenue_gid, cell)
        return raw is not None and raw != ''

    def anchor_value(self, cell):
        kind, value = native_cell(self.branch.book, self.branch.revenue_gid, cell)
        if kind not in ('date', 'datetime', 'string') or value is None or value == '':
            raise StructureError('Invalid date/week anchor (' + cell + ')')
        return (kind, value)

    def is_reporting_date(self, cell, day):
        kind, value = native_cell(self.branch.book, self.branch.revenue_gid, cell)
        if kind == 'string':
            from .core import date_matches
            return date_matches(value, day)
        match = re.match('Date\\((\\d{4}),(\\d{1,2}),(\\d{1,2})(?:,|\\))', str(value)) if kind in ('date', 'datetime') else None
        return bool(match and dt.date(int(match[1]), int(match[2]) + 1, int(match[3])) == day)

    def check_anchors(self):
        for cell, expected in self.anchors.items():
            for attempt in range(3):
                try:
                    if self.anchor_value(cell) == expected:
                        break
                except StructureError:
                    pass
                self.page.wait_for_timeout(250)
            else:
                raise StructureError('Revenue date/week moved or unreadable (' + cell + ')')

    def put_blank(self, cell, result):
        if cell not in self.allowed:
            raise StructureError('Write outside approved revenue cells')
        self.check_anchors()
        if self.stable_formula(cell):
            return False
        self.select(cell)
        self.page.evaluate('(text) => navigator.clipboard.writeText(text)', result)
        self.page.keyboard.press('Control+V')
        self.page.wait_for_timeout(250)
        self.page.keyboard.press('Enter')
        for _ in range(8):
            self.page.wait_for_timeout(500)
            actual = self.formula(cell)
            if same_cell_value(actual, result):
                self._wait_persisted(cell, result)
                return True
        raise StructureError('Revenue write not verified')

    def _wait_persisted(self, cell, result):
        from decimal import Decimal
        from .core import number
        for _ in range(8):
            _, raw = native_cell(self.branch.book, self.branch.revenue_gid, cell)
            matched = raw is not None and same_cell_value(str(raw), result)
            if raw is not None and (not matched):
                try:
                    expected = number(result) / (100 if str(result).endswith('%') else 1)
                    matched = abs(number(str(raw)) - expected) <= Decimal('0.0000000001')
                except StructureError:
                    pass
            if matched:
                self.page.keyboard.press('Escape')
                self.page.wait_for_timeout(1000)
                return
            self.page.wait_for_timeout(750)
        raise StructureError('Written cell not persisted (' + cell + ')')

    def replace_if_unchanged(self, cell, expected, result):
        """Replace a date-anchored approved reason scalar only if its old value still matches."""
        if cell not in self.allowed:
            raise StructureError('Write outside approved revenue cells')
        self.check_anchors()
        actual = self.stable_formula(cell)
        if actual.startswith('=') or not same_cell_value(actual, expected):
            return False
        _, raw = native_cell(self.branch.book, self.branch.revenue_gid, cell)
        if raw is None or not same_cell_value(str(raw), expected):
            return False
        self.select(cell)
        self.page.evaluate('(text) => navigator.clipboard.writeText(text)', result)
        self.page.keyboard.press('Control+V')
        self.page.wait_for_timeout(250)
        self.page.keyboard.press('Enter')
        for _ in range(8):
            self.page.wait_for_timeout(500)
            if same_cell_value(self.formula(cell), result):
                self._wait_persisted(cell, result)
                return True
        raise StructureError('Reason correction write not verified')
