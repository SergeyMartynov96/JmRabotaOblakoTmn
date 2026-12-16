"""Read-only adapters for the owner's three additional BI sources."""
import json
import re
import time
import os
import ssl
import urllib.error
import urllib.parse
from html.parser import HTMLParser
from .core import StructureError
from .io import SU
from .extended_core import daily_query
BI = 'https://bi.lifemart.ru'
BI_INDEX = '/handbook/biSupersetSettings/index'
INVOICES = '/turnover/waybill/report'
CHARTS = {'uv': (37, 'Упущенная выручка. Период. Магазины. % (мета) 2.0', 3770), 'osa': (56, 'OSA % по in_stock Готовая еда + Япония', 3696), 'reasons': (241, 'Списания. Причины. Период, %', 4412)}

def browser_transport_failure(exc):
    codes = ('ERR_CONNECTION_TIMED_OUT', 'ERR_CONNECTION_RESET', 'ERR_CONNECTION_CLOSED', 'ERR_CONNECTION_REFUSED', 'ERR_NAME_NOT_RESOLVED', 'ERR_NETWORK_CHANGED', 'ERR_INTERNET_DISCONNECTED', 'ERR_TIMED_OUT', 'ERR_EMPTY_RESPONSE')
    if type(exc).__module__.startswith('playwright.'):
        for code in codes:
            if 'net::' + code in str(exc):
                print('BI: browser network failure ' + code, flush=True)
                return ConnectionError('Browser network transport unavailable')
        for code in ('ETIMEDOUT', 'ECONNRESET', 'ECONNREFUSED', 'EAI_AGAIN', 'ENOTFOUND', 'EPIPE'):
            if re.search('\\b' + code + '\\b', str(exc)):
                print('SU/BI: browser network failure ' + code, flush=True)
                return ConnectionError('Browser network transport unavailable')
    return exc

class BILinks(HTMLParser):

    def __init__(self):
        super().__init__()
        self.links = []
        self.csrf = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get('name') in ('csrf_token', 'csrf-token'):
            self.csrf = a.get('value') or a.get('content')
        if a.get('data-bootstrap'):
            try:
                self.csrf = json.loads(a['data-bootstrap']).get('common', {}).get('csrf_token') or self.csrf
            except (ValueError, TypeError):
                pass
        if tag == 'a':
            href = dict(attrs).get('href')
            if href:
                self.links.append(href)

class BIReports:

    def __init__(self, browser, client, *, browser_login=False):
        self.browser = browser
        self.client = client
        self.context = None
        self.browser_login = browser_login
        self.templates = {}
        self.cache = {}
        self._auth_error = None
        self.csrf = None

    def authenticate(self):
        if self._auth_error is not None:
            raise self._auth_error
        try:
            self._authenticate()
        except Exception as exc:
            self._auth_error = browser_transport_failure(exc)
            if self._auth_error is exc:
                raise
            raise self._auth_error from None

    def _authenticate(self):
        if self.context is not None:
            return
        if self._auth_error is not None:
            raise self._auth_error
        links = [BI + '/login/accounting?' + urllib.parse.urlencode({'next': '/superset/dashboard/37/'})]
        print('BI: opening accounting session', flush=True)
        if not self.browser_login:
            try:
                self.client.ensure_authenticated()
            except urllib.error.HTTPError:
                raise
            except (TimeoutError, urllib.error.URLError) as exc:
                if isinstance(getattr(exc, 'reason', None), ssl.SSLCertVerificationError):
                    raise
                self.browser_login = True
                print('BI: HTTP login transport unavailable; using the normal active Chrome sign-in page', flush=True)
        context = self.browser.new_context()
        try:
            for handler in self.client.opener.handlers if self.client._authenticated else []:
                if hasattr(handler, 'cookiejar'):
                    context.add_cookies([{'name': c.name, 'value': c.value, 'domain': c.domain, 'path': c.path, 'secure': c.secure} for c in handler.cookiejar])

            def session_documents(route):
                if route.request.resource_type in ('image', 'media', 'font'):
                    route.abort()
                else:
                    route.continue_()
            page = context.new_page()
            try:
                context.route('**/*', session_documents)
                self._open_su_home(page)
                started = time.monotonic()
                page.bring_to_front()
                print('BI: accounting document navigation', flush=True)
                response = page.goto(links[0], wait_until='commit', timeout=180000)
                if response is None or response.status != 200:
                    raise StructureError('BI authentication HTTP ' + str(response.status if response else 0))
                remaining = max(1, int(180000 - (time.monotonic() - started) * 1000))
                print('BI: accounting document received; waiting for Superset', flush=True)
                page.wait_for_url(BI + '/superset/**', wait_until='commit', timeout=remaining)
                location = urllib.parse.urlsplit(page.url)
                if location.hostname != 'bi.lifemart.ru' or not location.path.startswith('/superset/'):
                    raise StructureError('BI authentication location failed')
                remaining = max(1, int(180000 - (time.monotonic() - started) * 1000))
                print('BI: Superset address reached; waiting for CSRF', flush=True)
                token = page.wait_for_function('() => {\n                    const input=document.querySelector(\'input[name="csrf_token"]\');\n                    if(input?.value) return input.value;\n                    const meta=document.querySelector(\'meta[name="csrf-token"]\');\n                    if(meta?.content) return meta.content;\n                    for(const el of document.querySelectorAll(\'[data-bootstrap]\')) {\n                        try { const value=JSON.parse(el.getAttribute(\'data-bootstrap\')).common?.csrf_token;\n                              if(value) return value; } catch {}\n                    }\n                    return false;\n                }', timeout=remaining)
                self.csrf = token.json_value()
                prepare = getattr(self, 'prepare_authenticated_page', None)
                if callable(prepare):
                    prepare(page, started + 180)
            except Exception:
                try:
                    state = page.evaluate('() => ({path:location.pathname,ready:document.readyState,\n                        csrf:!!(document.querySelector(\'input[name="csrf_token"]\')?.value || document.querySelector(\'meta[name="csrf-token"]\')?.content || document.querySelector(\'[data-bootstrap]\')),\n                        password_form:!!document.querySelector(\'input[type="password"]\'),\n                        forms:document.forms.length})')
                    print(json.dumps({'bi_auth_failure_state': state}), flush=True)
                    snapshot = getattr(self, 'auth_failure_snapshot', None)
                    if snapshot:
                        snapshot(page, state)
                except Exception:
                    print('BI: authentication state unavailable', flush=True)
                raise
            finally:
                if getattr(self, 'report_page', None) is not page:
                    page.close()
                context.unroute('**/*', session_documents)
            adopt = getattr(self.client, 'adopt_browser_session', None)
            if callable(adopt):
                adopt(context, verified=bool(self.csrf))
            self.context = context
            print('BI: session authenticated', flush=True)
        except Exception as exc:
            self._auth_error = exc
            context.close()
            raise

    def _load_su_home_document(self, page, deadline):
        from playwright.sync_api import TimeoutError as BrowserTimeout

        def remaining():
            return max(1, int((deadline - time.monotonic()) * 1000))
        for attempt in range(2):
            page.bring_to_front()
            try:
                response = page.goto(SU + '/', wait_until='commit', timeout=min(60000, remaining())) if attempt == 0 else page.reload(wait_until='commit', timeout=remaining())
                if response is None or response.status != 200:
                    raise StructureError('SU home HTTP ' + str(response.status if response else 0))
                location = urllib.parse.urlsplit(page.url)
                if (location.scheme, location.hostname) != ('https', 'su.lifemart.ru'):
                    raise StructureError('SU home left approved origin')
                if location.path == '/site/login':
                    return True
                if location.path not in ('/', '/dashboad/dashboad/index'):
                    raise StructureError('SU home did not reach the main dashboard')
                page.wait_for_function('() => document.readyState===\'complete\' &&\n                    !document.querySelector(\'input[type="password"]\') && !!document.body', timeout=min(60000, remaining()) if attempt == 0 else remaining())
                return False
            except BrowserTimeout:
                if attempt or time.monotonic() >= deadline:
                    raise
                print('SU: reloading incomplete home page within the same three-minute window', flush=True)

    def _open_su_home(self, page):
        print('SU: opening home page before BI', flush=True)
        if self._load_su_home_document(page, time.monotonic() + 180):
            self._su_home_login_form = True
            try:
                self._browser_login(page)
            finally:
                self._su_home_login_form = False
            if self._load_su_home_document(page, time.monotonic() + 180):
                raise StructureError('SU authenticated home unavailable')
        print('{"su_home_ready":true,"start_from_root":true}', flush=True)

    def _load_su_login_form(self, page, deadline):
        """Retry one incomplete native GET before any credentials are submitted."""
        from playwright.sync_api import TimeoutError as BrowserTimeout

        def remaining():
            return max(1, int((deadline - time.monotonic()) * 1000))
        for attempt in range(2):
            page.bring_to_front()
            reused = attempt == 0 and getattr(self, '_su_home_login_form', False)
            response = None if reused else page.goto(SU + '/', wait_until='commit', timeout=remaining()) if attempt == 0 else page.reload(wait_until='commit', timeout=remaining())
            if not reused and (response is None or response.status != 200):
                raise StructureError('SU login page HTTP ' + str(response.status if response else 0))
            location = urllib.parse.urlsplit(page.url)
            if location.scheme != 'https' or location.hostname != 'su.lifemart.ru' or location.path != '/site/login':
                raise StructureError('Unexpected SU login location')
            print('BI: SU login document received', flush=True)
            try:
                page.wait_for_function('() => !!document.querySelector(\'input[name="LoginForm[username]"]\') && !!document.querySelector(\'input[name="LoginForm[password]"]\')', timeout=min(60000, remaining()) if attempt == 0 else remaining())
                return
            except BrowserTimeout:
                if attempt or time.monotonic() >= deadline:
                    raise
                print('BI: reloading an incomplete SU sign-in document within the same window', flush=True)

    def _browser_login(self, page):
        username = os.getenv('LIFEMART_LOGIN')
        password = os.getenv('LIFEMART_PASSWORD')
        if not (username and password):
            raise StructureError('SU credentials must be configured in GitHub Actions Secrets')
        print('BI: signing into SU in Chrome', flush=True)
        deadline = time.monotonic() + 180

        def remaining():
            return max(1, int((deadline - time.monotonic()) * 1000))
        self._load_su_login_form(page, deadline)
        page.locator('input[name="LoginForm[username]"]').fill(username, timeout=remaining())
        password_field = page.locator('input[name="LoginForm[password]"]')
        password_field.fill(password, timeout=remaining())
        print('BI: submitting SU sign-in form', flush=True)
        form = page.locator('form').filter(has=password_field)
        with page.expect_navigation(wait_until='commit', timeout=remaining()) as navigation:
            form.locator('button[type="submit"], input[type="submit"]').first.click(timeout=remaining())
        response = navigation.value
        if response is not None and response.status in (429, 500, 502, 503, 504):
            raise ConnectionError('Temporary SU sign-in HTTP ' + str(response.status))
        if response is None or response.status != 200:
            raise StructureError('SU sign-in response HTTP ' + str(response.status if response else 0))
        location = urllib.parse.urlsplit(page.url)
        if location.hostname != 'su.lifemart.ru' or location.path == '/site/login':
            raise StructureError('SU browser login failed')
        print('BI: SU browser session authenticated', flush=True)

    def api(self, path, data=None):
        self.authenticate()
        if not (path.startswith('/api/v1/dashboard/') or path.startswith('/api/v1/chart/') or path == '/api/v1/security/csrf_token/'):
            raise StructureError('Unapproved BI read endpoint')
        token = None
        if data is not None:
            if path != '/api/v1/chart/data':
                raise StructureError('Only BI query POST allowed')
            token = self.csrf or self.api('/api/v1/security/csrf_token/').get('result')
            if not token:
                raise StructureError('BI read token unavailable')
        deadline = time.monotonic() + 180
        for attempt in range(2):
            timeout = 180000
            if attempt:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ConnectionError('BI transport deadline exhausted')
                timeout = max(1, int(remaining * 1000))
            try:
                if data is None:
                    response = self.context.request.get(BI + path, timeout=timeout)
                else:
                    response = self.context.request.post(BI + path, data=data, headers={'X-CSRFToken': token, 'Referer': BI + '/'}, timeout=timeout)
            except Exception as exc:
                if not type(exc).__module__.startswith('playwright.') or type(exc).__name__ not in ('Error', 'TimeoutError', 'TargetClosedError'):
                    raise
                if attempt == 1 or time.monotonic() >= deadline:
                    raise ConnectionError('BI transport unavailable') from None
                print('BI: retrying a transient read failure within the three-minute limit', flush=True)
                continue
            if response.status in (429, 500, 502, 503, 504):
                if attempt == 1 or time.monotonic() >= deadline:
                    raise ConnectionError('BI temporarily unavailable HTTP ' + str(response.status))
                print('BI: retrying a transient server response within the three-minute limit', flush=True)
                continue
            break
        try:
            payload = response.json()
        except Exception:
            raise StructureError('BI non-JSON response HTTP ' + str(response.status) + ' at ' + path) from None
        if response.status != 200:
            types = ','.join((str(e.get('error_type', 'unknown')) for e in payload.get('errors', []) if isinstance(e, dict)))
            raise StructureError('BI read unsuccessful HTTP ' + str(response.status) + ' at ' + path + ' ' + types)
        if payload.get('errors'):
            raise StructureError('BI query rejected: ' + ','.join((str(e.get('error_type', 'unknown')) for e in payload['errors'])))
        return payload

    def template(self, kind):
        if isinstance(self.templates.get(kind), Exception):
            raise self.templates[kind]
        try:
            return self._template(kind)
        except Exception as exc:
            self.templates[kind] = exc
            raise

    def _template(self, kind):
        if kind not in self.templates:
            dashboard, title, chart_id = CHARTS[kind]
            detail = self.api(f'/api/v1/chart/{chart_id}').get('result', {})
            if detail.get('slice_name') != title:
                raise StructureError('BI chart title changed')
            form = detail.get('form_data') or detail.get('params') or {}
            if isinstance(form, str):
                form = json.loads(form)
            if not isinstance(form, dict) or not form:
                raise StructureError('BI chart form unavailable')
            form['slice_id'] = chart_id
            context = detail.get('query_context')
            if isinstance(context, str):
                context = json.loads(context)
            if not context:
                raise StructureError('BI saved query unavailable')
            self.templates[kind] = (form, context)
        return self.templates[kind]

    def read(self, kind, branch, day):
        cache_key = (kind, branch.department, day)
        if cache_key not in self.cache:
            try:
                form, context = self.template(kind)
                query = daily_query(context, day, branch.title)
                if kind == 'osa':
                    q = query['queries'][0]
                    metrics = [m for m in q.get('metrics', []) if (m.get('label') if isinstance(m, dict) else m) == 'OSA "На 20:00"']
                    if len(metrics) != 1:
                        raise StructureError('OSA 20:00 metric missing or duplicated')
                    q['metrics'] = metrics
                    q['post_processing'] = []
                query['form_data'] = {**form, 'dashboardId': CHARTS[kind][0], 'time_range': query['queries'][0]['time_range'], 'time_grain_sqla': 'P1D', 'extra_form_data': {'time_range': query['queries'][0]['time_range'], 'filters': [{'col': 'title', 'op': 'IN', 'val': [branch.title]}]}}
                self.cache[cache_key] = self.api('/api/v1/chart/data', query)
            except Exception as exc:
                self.cache[cache_key] = exc
        result = self.cache[cache_key]
        if isinstance(result, Exception):
            raise result
        return result

    def close(self):
        if self.context is not None:
            self.context.close()

class ExtraSources:

    def __init__(self, browser, client):
        self.bi = BIReports(browser, client)
        self.client = client

    def read(self, kind, branch, day):
        from .extended_core import bi_percent, bi_reasons, invoice_total
        from .config import INVOICE_SUPPLIERS
        if kind == 'invoices':
            self.client.ensure_authenticated()
            params = {'Waybill[insert_date_from]': day.strftime('%d.%m.%Y'), 'Waybill[insert_date_to]': day.strftime('%d.%m.%Y'), 'Waybill[recipient_id][]': [str(branch.department)], 'Waybill[contractor_id][]': list(INVOICE_SUPPLIERS), 'Waybill[itemsOnPage]': '1000', 'yt19': 'Сформировать'}
            html = self.client.request(INVOICES + '?' + urllib.parse.urlencode(params, doseq=True))
            return invoice_total(html, branch.title, day, INVOICE_SUPPLIERS)
        payload = self.bi.read(kind, branch, day)
        if kind == 'reasons':
            return bi_reasons(payload, 'Списания %')
        metric = {'uv': 'УВ, % от общей выручки', 'osa': 'OSA "На 20:00"'}[kind]
        return bi_percent(payload, metric, branch.title, day, kind)

    def close(self):
        self.bi.close()
