"""Reimburse access: one Shelly login, no data access for Reimburse-only accounts. Temporary SQLite only."""
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.routing import APIRoute

from app import db, security
from app.main import app
from test_app import client, login  # noqa: F401

ORIGIN = security.PUBLIC_ORIGIN
PASSWORDS = {'admin': 'test-admin-password-long', 'viewer': 'test-viewer-password-long',
             'inventory-control': 'test-inventory-password-long'}
NEW_PASSWORD = 'reimburse-password-long'
BUILTINS = ('admin', 'viewer', 'operator-produksi', 'inventory-control', 'admin-gudang')

# Every other /shelly/api route must answer 403 to a Reimburse-only session.
OPEN_TO_REIMBURSE = {
    ('GET', '/shelly/api/health'), ('HEAD', '/shelly/api/health'), ('GET', '/shelly/api/me'),
    ('POST', '/shelly/api/logout'), ('POST', '/shelly/api/password'), ('GET', '/shelly/api/reimburse/me'),
    ('POST', '/shelly/api/login'), ('POST', '/shelly/api/kiosk/login'), ('POST', '/shelly/api/gudang/login'),
    ('POST', '/shelly/api/thermo/ingest'),  # device token, no user session
}
# These doors read their own cookie, so the dashboard session does not exist for them: 401.
OTHER_COOKIE_PREFIXES = ('/shelly/api/production/kiosk/', '/shelly/api/kiosk/', '/shelly/api/gudang/')


def sign_in(client, username, password=None):
    """Return self-contained headers so several sessions can be used side by side."""
    client.cookies.clear()
    response = client.post('/shelly/api/login', headers={'Origin': ORIGIN},
                           json={'username': username, 'password': password or PASSWORDS.get(username, NEW_PASSWORD)})
    assert response.status_code == 200, response.text
    token = client.cookies['shelly_session']
    client.cookies.clear()
    return {'Origin': ORIGIN, 'X-CSRF-Token': response.json()['csrf'], 'Content-Type': 'application/json',
            'Cookie': f'shelly_session={token}'}


def create(client, admin, username='budi-lapangan', password=NEW_PASSWORD, current=PASSWORDS['admin']):
    return client.post('/shelly/api/accounts', headers=admin,
                       json={'username': username, 'password': password, 'current_password': current})


def grant(client, admin, username, allowed=True):
    return client.put(f'/shelly/api/accounts/{username}/reimburse', headers=admin, json={'allowed': allowed})


def remove(client, admin, username, current=PASSWORDS['admin']):
    return client.request('DELETE', f'/shelly/api/accounts/{username}', headers=admin,
                          json={'current_password': current})


def change_password(client, headers, current, new, target=None):
    return client.post('/shelly/api/password', headers=headers,
                       json={'current_password': current, 'new_password': new, 'target': target})


def reimburse_me(client, headers):
    return client.get('/shelly/api/reimburse/me', headers=headers)


def stored_access():
    with db.connect() as c:
        row = c.execute("SELECT value FROM meta WHERE key='reimburse_access'").fetchone()
    return json.loads(row['value']) if row else None


def usernames():
    with db.connect() as c:
        return {r['username'] for r in c.execute('SELECT username FROM users')}


@pytest.fixture
def admin(client):
    return sign_in(client, 'admin')


@pytest.fixture
def reimburse(client, admin):
    assert create(client, admin).status_code == 200
    return sign_in(client, 'budi-lapangan')


def test_reimburse_account_uses_the_same_login_and_cookie(client, reimburse):
    assert client.get('/shelly/api/me', headers=reimburse).json() == {
        'username': 'budi-lapangan', 'role': 'reimburse', 'csrf': reimburse['X-CSRF-Token'], 'reimburse': True}
    assert reimburse_me(client, reimburse).json() == {
        'username': 'budi-lapangan', 'role': 'reimburse', 'csrf': reimburse['X-CSRF-Token']}
    assert client.post('/shelly/api/logout', headers=reimburse, json={}).status_code == 200
    assert reimburse_me(client, reimburse).status_code == 401
    assert client.get('/shelly/api/me', headers=reimburse).status_code == 401


def test_reimburse_me_needs_a_session(client):
    assert client.get('/shelly/api/reimburse/me').status_code == 401
    assert reimburse_me(client, {'Cookie': 'shelly_session=forged'}).status_code == 401


def test_reimburse_role_cannot_use_the_kiosk_or_gudang_doors(client, reimburse):
    for door in ('/shelly/api/kiosk/login', '/shelly/api/gudang/login'):
        security.ATTEMPTS.clear()
        response = client.post(door, headers={'Origin': ORIGIN},
                               json={'username': 'budi-lapangan', 'password': NEW_PASSWORD})
        assert response.status_code == 401, door


def api_routes():
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith('/shelly/api/'):
            for method in route.methods:
                yield method, route.path


def test_every_other_api_route_rejects_a_reimburse_only_session(client, reimburse):
    routes = set(api_routes())
    assert OPEN_TO_REIMBURSE <= routes, 'stale exception list'
    swept = sorted(routes - OPEN_TO_REIMBURSE)
    assert len(swept) > 50
    wrong = {}
    for method, path in swept:
        url = re.sub(r'\{[^}]+\}', '1', path)
        body = None if method == 'GET' else {}
        status = client.request(method, url, headers=reimburse, json=body).status_code
        expected = 401 if path.startswith(OTHER_COOKIE_PREFIXES) else 403
        if status != expected:
            wrong[(method, path)] = status
    assert wrong == {}


@pytest.mark.parametrize('username', ['viewer', 'inventory-control'])
def test_existing_accounts_need_an_explicit_grant_and_lose_it_immediately(client, admin, username):
    person = sign_in(client, username)
    assert client.get('/shelly/api/me', headers=person).json()['reimburse'] is False
    assert reimburse_me(client, person).status_code == 403

    assert grant(client, admin, username).status_code == 200
    assert client.get('/shelly/api/me', headers=person).json()['reimburse'] is True
    assert reimburse_me(client, person).status_code == 200
    assert client.get('/shelly/api/production/report', headers=person).status_code == 200

    assert grant(client, admin, username, False).status_code == 200
    assert reimburse_me(client, person).status_code == 403
    assert client.get('/shelly/api/me', headers=person).json()['reimburse'] is False


def test_revoking_a_reimburse_only_account_applies_to_its_active_session(client, admin, reimburse):
    assert grant(client, admin, 'budi-lapangan', False).status_code == 200
    assert reimburse_me(client, reimburse).status_code == 403
    assert client.get('/shelly/api/me', headers=reimburse).json()['reimburse'] is False
    assert client.get('/shelly/api/dashboard', headers=reimburse).status_code == 403


def test_admin_is_always_allowed_and_cannot_be_toggled(client, admin):
    assert reimburse_me(client, admin).status_code == 200
    assert grant(client, admin, 'admin', False).status_code == 400
    assert reimburse_me(client, admin).status_code == 200


def test_kiosk_and_gudang_are_never_allowed_and_keep_working(client, admin):
    with db.connect() as c:
        db.set_meta(c, 'reimburse_access', ['admin-gudang', 'operator-produksi'])
    listed = {a['username']: a['reimburse'] for a in client.get('/shelly/api/accounts', headers=admin).json()}
    assert listed['operator-produksi'] is False and listed['admin-gudang'] is False
    for username in ('operator-produksi', 'admin-gudang'):
        assert grant(client, admin, username).status_code == 400
    for door, username, password in (('kiosk', 'operator-produksi', 'test-kiosk-password-long'),
                                     ('gudang', 'admin-gudang', 'test-gudang-password-long')):
        client.cookies.clear()
        response = client.post(f'/shelly/api/{door}/login', headers={'Origin': ORIGIN},
                               json={'username': username, 'password': password})
        assert response.status_code == 200
        assert client.get(f'/shelly/api/{door}/me').status_code == 200
        assert client.get('/shelly/api/reimburse/me').status_code == 401
        assert client.get('/shelly/api/me').status_code == 401


def test_account_list_shows_access_without_hashes(client, admin, reimburse):
    response = client.get('/shelly/api/accounts', headers=admin)
    assert response.status_code == 200
    assert all(set(a) == {'username', 'role', 'reimburse'} for a in response.json())
    assert {a['username']: (a['role'], a['reimburse']) for a in response.json()} == {
        'admin': ('admin', True), 'viewer': ('viewer', False), 'inventory-control': ('inventory', False),
        'operator-produksi': ('kiosk', False), 'admin-gudang': ('gudang', False),
        'budi-lapangan': ('reimburse', True)}


def test_access_list_is_stored_sorted(client, admin):
    assert create(client, admin, 'zaki').status_code == 200
    assert grant(client, admin, 'viewer').status_code == 200
    assert create(client, admin, 'agus').status_code == 200
    assert grant(client, admin, 'viewer').status_code == 200
    assert stored_access() == ['agus', 'viewer', 'zaki']


def test_two_admins_granting_at_once_do_not_overwrite_each_other(client, admin, monkeypatch):
    read = security.reimburse_access

    def slow_read(c):
        names = read(c)
        time.sleep(.3)
        return names

    monkeypatch.setattr(security, 'reimburse_access', slow_read)
    start = threading.Barrier(2)

    def give(username):
        start.wait(timeout=5)
        return grant(client, admin, username).status_code

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(give, ['viewer', 'inventory-control'])) == [200, 200]
    assert stored_access() == ['inventory-control', 'viewer']


@pytest.mark.parametrize('raw', ['not json', '', 'null', '"viewer"', '{"viewer": true}', '["viewer", 7]'])
def test_broken_access_list_fails_closed_without_server_errors(client, admin, raw):
    viewer = sign_in(client, 'viewer')
    with db.connect() as c:
        c.execute("INSERT INTO meta VALUES ('reimburse_access', ?)", (raw,))
    assert reimburse_me(client, viewer).status_code == 403
    response = client.get('/shelly/api/me', headers=viewer)
    assert response.status_code == 200 and response.json()['reimburse'] is False
    assert reimburse_me(client, admin).status_code == 200
    assert client.get('/shelly/api/accounts', headers=admin).status_code == 200
    assert grant(client, admin, 'viewer').status_code == 200
    assert stored_access() == ['viewer']


@pytest.mark.parametrize('broken', [{'X-CSRF-Token': 'forged'}, {'Origin': 'https://evil.example'},
                                    {'X-CSRF-Token': ''}, {'Origin': ''}])
def test_account_writes_need_csrf_token_and_origin(client, admin, reimburse, broken):
    bad = {**admin, **broken}
    assert create(client, bad, 'orang-baru').status_code == 403
    assert grant(client, bad, 'budi-lapangan', False).status_code == 403
    assert remove(client, bad, 'budi-lapangan').status_code == 403
    assert 'orang-baru' not in usernames()
    assert reimburse_me(client, reimburse).status_code == 200


@pytest.mark.parametrize('username', ['viewer', 'inventory-control', 'budi-lapangan'])
def test_only_admin_manages_accounts(client, reimburse, username):
    person = reimburse if username == 'budi-lapangan' else sign_in(client, username)
    own = PASSWORDS.get(username, NEW_PASSWORD)
    assert client.get('/shelly/api/accounts', headers=person).status_code == 403
    assert create(client, person, 'orang-baru', current=own).status_code == 403
    assert grant(client, person, 'viewer').status_code == 403
    assert remove(client, person, 'budi-lapangan', current=own).status_code == 403
    assert usernames() == {*BUILTINS, 'budi-lapangan'}


def test_anonymous_cannot_manage_accounts(client):
    headers = {'Origin': ORIGIN, 'Content-Type': 'application/json'}
    assert client.get('/shelly/api/accounts').status_code == 401
    assert create(client, headers).status_code == 401
    assert grant(client, headers, 'viewer').status_code == 401
    assert remove(client, headers, 'viewer').status_code == 401


@pytest.mark.parametrize('username', BUILTINS)
def test_builtin_names_cannot_be_created_or_deleted(client, admin, username):
    assert remove(client, admin, username).status_code == 400
    assert username in usernames()
    assert create(client, admin, username).status_code == 409


def test_builtin_name_is_reserved_even_before_its_account_exists(client, admin):
    with db.connect() as c:
        c.execute("DELETE FROM users WHERE username='operator-produksi'")
    assert create(client, admin, 'operator-produksi').status_code == 409
    assert 'operator-produksi' not in usernames()


def test_duplicate_account_is_refused_and_keeps_its_password(client, admin, reimburse):
    assert create(client, admin, password='another-password-long').status_code == 409
    assert sign_in(client, 'budi-lapangan')


@pytest.mark.parametrize('username', ['ab', 'Budi', 'budi lapangan', '-budi', 'a' * 33, 'budi_1', 'budi\n'])
def test_invalid_username_is_refused(client, admin, username):
    assert create(client, admin, username).status_code == 422
    assert usernames() == set(BUILTINS)


@pytest.mark.parametrize('password', ['short-pass-13', 'x' * 257])
def test_password_length_is_enforced(client, admin, password):
    assert create(client, admin, password=password).status_code == 422
    assert usernames() == set(BUILTINS)


def test_grant_and_delete_report_unknown_accounts(client, admin):
    assert grant(client, admin, 'tidak-ada').status_code == 404
    assert remove(client, admin, 'tidak-ada').status_code == 404
    assert client.put('/shelly/api/accounts/viewer/reimburse', headers=admin,
                      json={'allowed': 'yes'}).status_code == 422
    assert stored_access() is None


@pytest.mark.parametrize('action', [lambda c, a: create(c, a, current='wrong-password-value'),
                                    lambda c, a: remove(c, a, 'budi-lapangan', current='wrong-password-value')])
def test_wrong_current_password_is_throttled(client, admin, action):
    security.ATTEMPTS.clear()
    for _ in range(10):
        response = action(client, admin)
        assert response.status_code == 400 and response.json()['detail'] == 'Kata sandi saat ini salah.'
    assert action(client, admin).status_code == 429
    assert create(client, admin).status_code == 429
    assert usernames() == set(BUILTINS)
    security.ATTEMPTS.clear()


def test_delete_removes_sessions_access_and_account(client, admin, reimburse):
    assert grant(client, admin, 'viewer').status_code == 200
    assert remove(client, admin, 'budi-lapangan').status_code == 200
    assert 'budi-lapangan' not in usernames() and stored_access() == ['viewer']
    with db.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM sessions WHERE username='budi-lapangan'").fetchone()[0] == 0
    assert reimburse_me(client, reimburse).status_code == 401
    security.ATTEMPTS.clear()
    assert client.post('/shelly/api/login', headers={'Origin': ORIGIN},
                       json={'username': 'budi-lapangan', 'password': NEW_PASSWORD}).status_code == 401


def test_admin_resets_a_reimburse_password_and_signs_it_out(client, admin, reimburse):
    response = change_password(client, admin, PASSWORDS['admin'], 'fresh-password-from-admin', 'budi-lapangan')
    assert response.status_code == 200 and response.json()['logout'] is False
    assert reimburse_me(client, reimburse).status_code == 401
    assert sign_in(client, 'budi-lapangan', 'fresh-password-from-admin')


def test_reimburse_account_changes_only_its_own_password(client, reimburse):
    for target in ('admin', 'viewer', 'tidak-ada'):
        assert change_password(client, reimburse, NEW_PASSWORD, 'my-own-new-password', target).status_code == 403
    response = change_password(client, reimburse, NEW_PASSWORD, 'my-own-new-password', 'budi-lapangan')
    assert response.status_code == 200 and response.json()['logout'] is True
    assert reimburse_me(client, reimburse).status_code == 401
    assert sign_in(client, 'budi-lapangan', 'my-own-new-password')
    assert sign_in(client, 'admin') and sign_in(client, 'viewer')


def test_password_target_rules_for_existing_accounts(client, admin):
    viewer = sign_in(client, 'viewer')
    assert change_password(client, viewer, PASSWORDS['viewer'], 'x' * 20, 'admin').status_code == 403
    assert change_password(client, admin, PASSWORDS['admin'], 'x' * 20, 'tidak-ada').status_code == 404
    assert change_password(client, admin, PASSWORDS['admin'], 'x' * 20, 'Not Valid').status_code == 422
    assert change_password(client, admin, PASSWORDS['admin'], 'x' * 20, 'viewer').status_code == 200
    assert client.get('/shelly/api/me', headers=viewer).status_code == 401


def test_access_list_does_not_leak_through_other_endpoints(client, admin, reimburse):
    for path in ('dashboard', 'settings', 'production/config', 'history'):
        response = client.get(f'/shelly/api/{path}', headers=admin)
        assert response.status_code == 200, path
        assert 'reimburse' not in response.text and 'budi-lapangan' not in response.text, path


def test_dashboard_login_helper_still_works_for_existing_roles(client):
    headers = login(client, 'viewer')
    assert client.get('/shelly/api/me').json() == {
        'username': 'viewer', 'role': 'viewer', 'csrf': headers['X-CSRF-Token'], 'reimburse': False}
