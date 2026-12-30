"""Warehouse-app authentication boundaries; every role against every login door. Temporary SQLite only."""
import json
import re
import struct
from pathlib import Path

import pytest
from app import db, security
from app.main import app
from gudang_support import GUDANG, GUDANG_PASSWORD, ORIGIN, client, gudang_login, headers, ship, warehouse  # noqa: F401
from test_app import login

ACCOUNTS = {'admin': 'test-admin-password-long', 'viewer': 'test-viewer-password-long',
            'inventory-control': 'test-inventory-password-long', 'operator-produksi': 'test-kiosk-password-long',
            'admin-gudang': GUDANG_PASSWORD}
DOORS = {'dashboard': '/shelly/api/login', 'kiosk': '/shelly/api/kiosk/login', 'gudang': GUDANG + '/login'}
ALLOWED = {('admin', 'dashboard'), ('viewer', 'dashboard'), ('inventory-control', 'dashboard'),
           ('operator-produksi', 'kiosk'), ('admin-gudang', 'gudang')}
TOKEN_COOKIES = ('shelly_session', 'shelly_kiosk', 'shelly_gudang', 'shelly_reimburse')


@pytest.mark.parametrize('door', DOORS)
@pytest.mark.parametrize('username', ACCOUNTS)
def test_every_role_is_accepted_only_at_its_own_login_door(client, username, door):
    security.ATTEMPTS.clear()
    response = client.post(DOORS[door], json={'username': username, 'password': ACCOUNTS[username]},
                           headers={'Origin': ORIGIN})
    assert response.status_code == (200 if (username, door) in ALLOWED else 401), response.text
    security.ATTEMPTS.clear()


def test_gudang_login_rejects_bad_credentials_and_missing_origin(client):
    for username, password in (('admin-gudang', 'wrong-password-value'), ('nobody', GUDANG_PASSWORD)):
        security.ATTEMPTS.clear()
        assert gudang_login(client, username, password)[0].status_code == 401
    security.ATTEMPTS.clear()
    assert client.post(GUDANG + '/login', json={'username': 'admin-gudang', 'password': GUDANG_PASSWORD}).status_code == 403


def test_anonymous_requests_are_rejected(client, warehouse):
    for method, path in (('GET', '/state'), ('GET', '/recent'), ('GET', '/history'), ('GET', '/me'),
                         ('GET', '/stock/1/movements'), ('POST', '/shipments'), ('POST', '/receipts'), ('POST', '/adjustments'), ('POST', '/logout')):
        assert client.request(method, GUDANG + path, headers={'Origin': ORIGIN}, json={} if method == 'POST' else None).status_code == 401, path


def test_writes_need_origin_and_csrf_token(client, headers, warehouse):
    body = {'request_key': 'gudang:csrf-check-00001', 'lines': [{'article_id': warehouse.fin_a, 'quantity': '1'}]}
    plain = {'Content-Type': 'application/json'}
    assert client.post(GUDANG + '/shipments', headers=plain, json=body).status_code == 403
    assert client.post(GUDANG + '/shipments', headers={**headers, 'Origin': 'https://evil.example'}, json=body).status_code == 403
    assert client.post(GUDANG + '/shipments', headers={**headers, 'X-CSRF-Token': 'forged'}, json=body).status_code == 403
    assert client.post(GUDANG + '/logout', headers=plain, json={}).status_code == 403
    assert client.get(GUDANG + '/me').status_code == 200
    assert ship(client, headers, warehouse.fin_a, '1').status_code == 200


def test_me_logout_and_independent_dashboard_session(client, warehouse):
    login(client, 'admin')
    _, headers = gudang_login(client)
    assert client.get(GUDANG + '/me').json() == {'username': 'admin-gudang', 'role': 'gudang', 'csrf': headers['X-CSRF-Token']}
    assert client.post(GUDANG + '/logout', headers=headers, json={}).status_code == 200
    assert client.get(GUDANG + '/me').status_code == 401 and client.get(GUDANG + '/state').status_code == 401
    assert client.get('/shelly/api/me').status_code == 200


def swap_cookie(client, name, token):
    client.cookies.clear()
    client.cookies.set(name, token, domain='suryakita.biz.id', path='/shelly')


def token_of(client, cookie):
    return client.cookies.get(cookie)


def test_other_roles_tokens_do_not_open_the_warehouse_api(client, warehouse):
    tokens = {}
    for username, door in (('admin', 'dashboard'), ('inventory-control', 'dashboard'), ('operator-produksi', 'kiosk')):
        client.cookies.clear()
        security.ATTEMPTS.clear()
        assert client.post(DOORS[door], json={'username': username, 'password': ACCOUNTS[username]},
                           headers={'Origin': ORIGIN}).status_code == 200
        tokens[username] = token_of(client, 'shelly_session' if door == 'dashboard' else 'shelly_kiosk')
    for username, token in tokens.items():
        swap_cookie(client, 'shelly_gudang', token)
        assert client.get(GUDANG + '/state').status_code == 403, username
        assert client.get(GUDANG + '/me').status_code == 403, username
    # A dashboard or kiosk login by itself carries no warehouse cookie at all.
    client.cookies.clear()
    login(client, 'admin')
    assert client.get(GUDANG + '/state').status_code == 401


def test_warehouse_token_is_refused_by_dashboard_and_kiosk_cookies(client, warehouse):
    _, headers = gudang_login(client)
    token = token_of(client, 'shelly_gudang')
    doors = {'shelly_session': ('/shelly/api/me', '/shelly/api/production/workflow/stock', '/shelly/api/dashboard'),
             'shelly_kiosk': ('/shelly/api/kiosk/me', '/shelly/api/production/kiosk/state')}
    for cookie, paths in doors.items():
        swap_cookie(client, cookie, token)
        assert all(client.get(path).status_code == 403 for path in paths), cookie


PUBLIC = {'/shelly/api/login', '/shelly/api/kiosk/login', '/shelly/api/reimburse/login', '/shelly/api/health',
          '/shelly/api/thermo/ingest'}


def api_routes():
    for route in app.routes:
        path = getattr(route, 'path', '')
        if path.startswith('/shelly/api/') and not path.startswith(GUDANG) and path not in PUBLIC:
            for method in sorted(route.methods - {'HEAD', 'OPTIONS'}):
                yield method, path.replace('{', '').replace('}', '')


def test_warehouse_account_cannot_call_any_dashboard_workflow_or_kiosk_endpoint(client, warehouse):
    _, headers = gudang_login(client)
    token = token_of(client, 'shelly_gudang')
    client.cookies.clear()
    for cookie in TOKEN_COOKIES:
        client.cookies.set(cookie, token, domain='suryakita.biz.id', path='/shelly')
    checked = 0
    for method, path in api_routes():
        concrete = '/'.join('1' if part.startswith(('identity', 'entry_id', 'item_id', 'worker_id', 'start', 'owner_id',
                                                       'alert_id', 'device_id')) else part for part in path.split('/'))
        response = client.request(method, concrete, headers=headers, content=json.dumps({}))
        assert response.status_code in (401, 403), (method, path, response.status_code)
        checked += 1
    assert checked > 60


def test_admin_can_reset_the_warehouse_password_which_signs_the_account_out(client, warehouse):
    gudang_login(client)
    assert client.get(GUDANG + '/state').status_code == 200
    admin = login(client, 'admin')
    response = client.post('/shelly/api/password', headers=admin, json={
        'current_password': 'test-admin-password-long', 'new_password': 'new-gudang-password-long', 'target': 'admin-gudang'})
    assert response.status_code == 200 and response.json()['logout'] is False
    assert client.get(GUDANG + '/state').status_code == 401
    security.ATTEMPTS.clear()
    assert gudang_login(client)[0].status_code == 401
    assert gudang_login(client, password='new-gudang-password-long')[0].status_code == 200
    assert client.post('/shelly/api/password', headers=admin, json={
        'current_password': 'test-admin-password-long', 'new_password': 'another-long-password', 'target': 'nobody-here'}).status_code == 404


def test_account_exists_only_when_its_password_is_configured(client, monkeypatch):
    with db.connect() as c:
        row = c.execute("SELECT role FROM users WHERE username='admin-gudang'").fetchone()
        assert row['role'] == 'gudang'
        c.execute("DELETE FROM users WHERE username='admin-gudang'")
    monkeypatch.delenv('GUDANG_ADMIN_PASSWORD')
    security.bootstrap_users()
    with db.connect() as c:
        assert c.execute("SELECT 1 FROM users WHERE username='admin-gudang'").fetchone() is None
    monkeypatch.setenv('GUDANG_ADMIN_PASSWORD', 'short')
    with pytest.raises(RuntimeError, match='GUDANG_ADMIN_PASSWORD'):
        security.bootstrap_users()


def test_pages_manifest_and_service_worker_are_served(client):
    page = client.get('/shelly/gudang')  # permanent redirect to the trailing-slash page
    assert page.status_code == 200 and 'APLIKASI GUDANG' in page.text and 'Gudang — Shelly' in page.text
    assert page.url.path == '/shelly/gudang/'
    assert client.head('/shelly/gudang/').status_code == 200
    redirect = client.get('/shelly/gudang', follow_redirects=False)
    assert redirect.status_code == 308 and redirect.headers['location'] == '/shelly/gudang/'
    manifest = client.get('/shelly/gudang/manifest.webmanifest')
    assert manifest.status_code == 200 and manifest.headers['content-type'].startswith('application/manifest+json')
    data = manifest.json()
    assert (data['short_name'], data['start_url'], data['scope'], data['display']) == ('Gudang', '/shelly/gudang/', '/shelly/gudang/', 'standalone')
    worker = client.get('/shelly/gudang/sw.js')
    assert worker.status_code == 200 and worker.headers['content-type'].startswith('text/javascript')
    assert 'addEventListener' in worker.text


def shell_paths():
    worker = (Path(__file__).resolve().parents[1] / 'app/static/gudang-sw.js').read_text(encoding='utf-8')
    block = re.search(r'SHELL_PATHS = \[(.*?)\];', worker, re.S).group(1)
    return re.findall(r"'(/[^']+)'", block), worker


def test_page_declares_pwa_metadata_and_stays_inside_the_csp(client):
    page = client.get('/shelly/gudang/').text
    for needle in ('rel="manifest" href="/shelly/gudang/manifest.webmanifest"', 'name="theme-color"', 'viewport-fit=cover',
                   'rel="apple-touch-icon"', 'name="apple-mobile-web-app-capable"', 'name="apple-mobile-web-app-title"'):
        assert needle in page, needle
    assert not re.search(r'<script(?![^>]*\bsrc=)', page) and ' style=' not in page and '<style' not in page
    assert not re.search(r'(?:src|href)="https?://', page)
    for path in re.findall(r'(?:src|href)="(/shelly/static/[^"]+)"', page):
        assert client.get(path).status_code == 200, path


def test_manifest_icons_are_png_files_of_the_declared_size(client):
    icons = client.get('/shelly/gudang/manifest.webmanifest').json()['icons']
    assert {(icon['sizes'], icon['purpose']) for icon in icons} == {('192x192', 'any'), ('512x512', 'any'), ('512x512', 'maskable')}
    for icon in icons:
        response = client.get(icon['src'])
        assert response.status_code == 200 and response.headers['content-type'] == 'image/png', icon['src']
        assert response.content[:8] == b'\x89PNG\r\n\x1a\n'
        width, height = struct.unpack('>II', response.content[16:24])
        assert f'{width}x{height}' == icon['sizes'], icon['src']
    apple = client.get('/shelly/static/gudang-apple-touch-180.png').content
    assert struct.unpack('>II', apple[16:24]) == (180, 180)


def test_gudang_icons_are_distinct_from_the_main_app(client):
    def icon_urls(page_path, manifest_path):
        links = re.findall(r'<link rel="(?:icon|apple-touch-icon)" href="([^"]+)"', client.get(page_path).text)
        return set(links) | {icon['src'] for icon in client.get(manifest_path).json()['icons']}

    gudang = icon_urls('/shelly/gudang/', '/shelly/gudang/manifest.webmanifest')
    main = icon_urls('/shelly/', '/shelly/manifest.webmanifest')
    assert len(gudang) == 4 and len(main) == 5  # favicon Gudang = ikon 192
    assert not {client.get(url).content for url in gudang} & {client.get(url).content for url in main}
    paths, _ = shell_paths()
    assert {url.split('?')[0] for url in gudang} <= set(paths)


def test_service_worker_precaches_only_served_shell_files_and_never_the_api(client):
    paths, worker = shell_paths()
    page = client.get('/shelly/gudang/').text
    assert '/shelly/gudang/' in paths and '/shelly/gudang/manifest.webmanifest' in paths
    assert set(re.findall(r'src="(/shelly/static/[^"]+\.js)"', page)) <= set(paths)
    assert '/shelly/static/gudang.css' in paths
    for path in paths:
        assert not path.startswith('/shelly/api/'), path
        assert client.get(path).status_code == 200, path
    assert "API_PREFIX = '/shelly/api/'" in worker and "request.method !== 'GET'" in worker
    assert "const CACHE_VERSION = 'gudang-shell-v" in worker and 'caches.delete' in worker
