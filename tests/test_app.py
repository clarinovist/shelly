import asyncio
import json
import os
import httpx
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import time
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from asgi_client import asgi_client

os.environ.update(DISABLE_COLLECTOR='true', ADMIN_PASSWORD='test-admin-password-long', VIEWER_PASSWORD='test-viewer-password-long',
                  KIOSK_OPERATOR_PASSWORD='test-kiosk-password-long', INVENTORY_CONTROL_PASSWORD='test-inventory-password-long',
                  GUDANG_ADMIN_PASSWORD='test-gudang-password-long', ENCRYPTION_KEY=Fernet.generate_key().decode())

from app import collector, db, security
from app.energy import TZ, normalize, period_totals, split_interval
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DATA_DIR', tmp_path)
    security.ATTEMPTS.clear()
    with asgi_client(app, base_url='https://suryakita.biz.id') as c:
        yield c


def login(client, user='admin'):
    passwords = {'inventory-control': 'test-inventory-password-long'}
    r = client.post('/shelly/api/login', json={'username': user, 'password': passwords.get(user, f'test-{user}-password-long')}, headers={'Origin': security.PUBLIC_ORIGIN})
    assert r.status_code == 200
    return {'Origin': security.PUBLIC_ORIGIN, 'X-CSRF-Token': r.json()['csrf'], 'Content-Type': 'application/json'}


def status(ts, wh=1000, power=2000):
    return {'_updated': datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%d %H:%M:%S'),
            '_dev_info': {'code': 'SPEM-003CEBEU', 'online': True},
            'em:0': {'total_act_power': power, **{f'{p}_voltage': 230 for p in 'abc'}, **{f'{p}_current': 10 for p in 'abc'}},
            'emdata:0': {'total_act': wh}, 'temperature:0': {'tC': 65},
            'wifi': {'ssid': 'sensitive'}, 'sys': {'mac': 'sensitive'}}


def sample(ts, wh=1000, power=2000):
    return normalize('meter1', status(ts, wh, power), ts)


def test_normalize_timestamp_privacy():
    now = int(time.time())
    result = sample(now)
    assert result['ts'] == now
    assert 'sensitive' not in json.dumps(result)
    assert result['power'] == 2000
    assert normalize('m', {}, now) is None
    s = status(now); s['em:0']['total_act_power'] = float('nan')
    assert normalize('m', s, now) is None
    s = status(now); del s['_updated']
    assert normalize('m', s, now) is None
    assert normalize('m', status(now + 600), now) is None


def test_split_midnight_conserves_energy():
    end = datetime(2026, 9, 16, 0, 1, tzinfo=TZ).timestamp()
    rows = split_interval(end - 120, end, 2)
    assert len(rows) == 2
    assert rows[0][:2] == ('2026-09-15', 1)
    assert rows[1][:2] == ('2026-09-16', 1)
    assert sum(r[2] for r in rows) == 120
    assert sum(r[3] for r in rows) == 120


def test_ingestion_duplicate_stale_reset_and_gap(client):
    ts = int(time.time()) - 7200
    with db.connect() as c:
        collector.ingest(c, sample(ts, 1000))
        collector.ingest(c, sample(ts + 30, 1010))
        collector.ingest(c, sample(ts + 30, 1010))
        collector.ingest(c, sample(ts - 30, 999))
        collector.ingest(c, sample(ts + 3600, 2010))
        collector.ingest(c, sample(ts + 3630, 5))
        collector.ingest(c, sample(ts + 3660, 15))
        assert c.execute('SELECT COUNT(*) FROM samples').fetchone()[0] == 5
        assert c.execute('SELECT SUM(kwh) FROM daily').fetchone()[0] == pytest.approx(1.02)
        assert c.execute('SELECT SUM(resets) FROM daily').fetchone()[0] == 1
        assert c.execute('SELECT SUM(estimated_seconds) FROM daily').fetchone()[0] > 0


def test_forecast_requires_coverage():
    now = datetime(2026, 9, 16, 12, tzinfo=TZ).timestamp()
    row = {'day': '2026-09-16', 'kwh': 100, 'seconds': 3600, 'estimated_seconds': 0, 'resets': 0}
    assert period_totals([row], now, now - 3600)['forecast_kwh'] is None
    assert period_totals([row], now, now - 10 * 86400)['forecast_kwh'] is None


def test_auth_cookie_and_guards(client):
    assert client.get('/shelly/api/dashboard').status_code == 401
    r = client.post('/shelly/api/login', json={'username': 'admin', 'password': 'test-admin-password-long'})
    assert r.status_code == 403
    headers = login(client)
    cookie = str(client.cookies)
    assert 'shelly_session' in cookie
    assert client.get('/shelly/api/dashboard').status_code == 200
    assert client.post('/shelly/api/logout', headers={'Content-Type': 'application/json'}).status_code == 403
    assert client.post('/shelly/api/logout', headers=headers).status_code == 200
    assert client.get('/shelly/api/me').status_code == 401


def test_viewer_cannot_write_settings_or_ack(client):
    headers = login(client, 'viewer')
    assert client.get('/shelly/api/settings').status_code == 403
    assert client.put('/shelly/api/settings', json={'site_name': 'changed'}, headers=headers).status_code == 403
    assert client.post('/shelly/api/alerts/1/ack', headers=headers).status_code == 403
    assert client.get('/shelly/api/history').status_code == 200
    assert client.get('/shelly/api/export').status_code == 200


def test_inventory_account_login_and_monitoring_boundaries(client):
    headers = login(client, 'inventory-control')
    me = client.get('/shelly/api/me').json()
    assert me['username'] == 'inventory-control' and me['role'] == 'inventory'
    assert client.get('/shelly/api/dashboard').status_code == 403
    assert client.get('/shelly/api/history').status_code == 403
    assert client.get('/shelly/api/alerts').status_code == 403
    assert client.get('/shelly/api/settings').status_code == 403
    assert client.post('/shelly/api/password', headers=headers, json={
        'current_password': 'test-inventory-password-long',
        'new_password': 'replacement-inventory-password',
    }).status_code == 200
    assert client.get('/shelly/api/me').status_code == 401
    assert client.post('/shelly/api/login', headers={'Origin': security.PUBLIC_ORIGIN}, json={
        'username': 'inventory-control', 'password': 'replacement-inventory-password',
    }).status_code == 200


def test_kiosk_account_cannot_log_into_dashboard(client):
    response = client.post('/shelly/api/login',
                           json={'username': 'operator-produksi', 'password': 'test-kiosk-password-long'},
                           headers={'Origin': security.PUBLIC_ORIGIN})
    assert response.status_code == 401
    assert client.get('/shelly/api/me').status_code == 401


def test_settings_encryption_validation_no_secret_reflection(client):
    headers = login(client)
    token = '123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ_123456789'
    data = {'site_name': 'Site Test', 'tariff': 1500, 'telegram_token': token, 'telegram_chat_id': '123456789', 'telegram_enabled': True}
    r = client.put('/shelly/api/settings', json=data, headers=headers)
    assert r.status_code == 200
    assert token not in r.text
    stored = db.settings()['telegram_token_encrypted']
    assert token not in stored
    assert security.cipher().decrypt(stored.encode()).decode() == token
    data['telegram_token'] = ''
    assert client.put('/shelly/api/settings', json=data, headers=headers).status_code == 200
    assert db.settings()['telegram_token_encrypted'] == stored
    data['telegram_token'] = 'invalid-secret-token'
    r = client.put('/shelly/api/settings', json=data, headers=headers)
    assert r.status_code == 422 and 'invalid-secret-token' not in r.text
    data['telegram_token'] = ''; data['voltage_min'] = 250; data['voltage_max'] = 200
    assert client.put('/shelly/api/settings', json=data, headers=headers).status_code == 422
    assert client.post('/shelly/api/login', content='a' * 17000, headers={'Content-Type': 'application/json'}).status_code == 413


def test_login_throttled(client):
    for _ in range(10):
        assert client.post('/shelly/api/login', json={'username': 'admin', 'password': 'wrong'}, headers={'Origin': security.PUBLIC_ORIGIN}).status_code == 401
    assert client.post('/shelly/api/login', json={'username': 'admin', 'password': 'wrong'}, headers={'Origin': security.PUBLIC_ORIGIN}).status_code == 429


def test_password_change_invalidates_sessions(client):
    headers = login(client)
    r = client.post('/shelly/api/password', json={'current_password': 'test-admin-password-long', 'new_password': 'a-new-password-for-tests'}, headers=headers)
    assert r.status_code == 200
    assert client.get('/shelly/api/me').status_code == 401


def test_admin_can_change_operations_account_passwords(client):
    headers = login(client)
    response = client.post('/shelly/api/password', headers=headers, json={
        'current_password': 'test-admin-password-long',
        'new_password': 'replacement-kiosk-password',
        'target': 'operator-produksi',
    })
    assert response.status_code == 200
    assert client.post('/shelly/api/kiosk/login', headers={'Origin': security.PUBLIC_ORIGIN}, json={
        'username': 'operator-produksi', 'password': 'replacement-kiosk-password',
    }).status_code == 200
    response = client.post('/shelly/api/password', headers=headers, json={
        'current_password': 'test-admin-password-long',
        'new_password': 'replacement-inventory-password',
        'target': 'inventory-control',
    })
    assert response.status_code == 200


def test_alert_sustained_and_recovery(client):
    now = int(time.time())
    with db.connect() as c:
        config = db.settings(c) | {'power_limit_kw': 1, 'alert_delay_seconds': 60}
        collector.ingest(c, sample(now, 1000, 2000))
        collector.evaluate_alerts(c, now, config)
        assert c.execute('SELECT COUNT(*) FROM alerts').fetchone()[0] == 0
        collector.evaluate_alerts(c, now + 60, config)
        collector.evaluate_alerts(c, now + 65, config)
        assert c.execute('SELECT COUNT(*) FROM alerts').fetchone()[0] == 1
        collector.evaluate_alerts(c, now + 200, config)
        power_alert = c.execute("SELECT * FROM alerts WHERE kind='power'").fetchone()
        assert power_alert['resolved'] is None  # offline is not recovery
        collector.ingest(c, sample(now + 210, 1010, 500))
        collector.evaluate_alerts(c, now + 210, config)
        assert c.execute('SELECT COUNT(*) FROM alerts WHERE resolved IS NULL').fetchone()[0] == 0


def test_dashboard_and_history_and_backup(client, monkeypatch):
    # A fixed mid-month clock keeps samples, sessions and the month window in
    # agreement; on the first minutes of a month the anchor moves back a month.
    today = datetime.now(TZ)
    anchor = today.replace(day=15, hour=12, minute=0, second=0, microsecond=0)
    if anchor > today:
        anchor = (today.replace(day=1) - timedelta(days=1)).replace(day=15, hour=12, minute=0, second=0, microsecond=0)
    now = int(anchor.timestamp())
    monkeypatch.setattr(time, 'time', lambda: float(now))
    with db.connect() as c:
        collector.ingest(c, sample(now - 90, 1000))
        collector.ingest(c, sample(now - 60, 1050))
        collector.ingest(c, sample(now - 30, 1080))
    login(client)
    r = client.get('/shelly/api/dashboard').json()
    assert r['totals']['month_kwh'] == pytest.approx(.08)
    assert r['totals']['month_cost'] is None
    assert 'sensitive' not in json.dumps(r)
    day = client.get('/shelly/api/history?period=24h').json()['points']
    assert day and 'a' in day[0]
    assert 'a' not in client.get('/shelly/api/history?period=30d').json()['points'][0]
    assert client.get('/shelly/api/history?period=bogus').status_code == 422
    assert client.get('/shelly/api/export?days=99999').status_code == 422
    assert '0.08' in client.get('/shelly/api/export').text
    collector.housekeeping(now)
    assert list((db.DATA_DIR / 'backups').glob('*.sqlite3'))
    assert client.get('/shelly/api/health').status_code == 200


def test_housekeeping_keeps_only_latest_daily_backup(client):
    now = int(time.time())
    folder = db.DATA_DIR / 'backups'
    folder.mkdir()
    day = datetime.fromtimestamp(now, TZ).date()
    for offset in (2, 3):
        (folder / f'shelly-{(day - timedelta(days=offset)).isoformat()}.sqlite3').write_bytes(b'old')
    (folder / 'shelly-manual.sqlite3').write_bytes(b'old')
    collector.housekeeping(now)
    today = f'shelly-{datetime.fromtimestamp(now, TZ).date().isoformat()}.sqlite3'
    backups = sorted(path.name for path in folder.glob('shelly-*.sqlite3'))
    assert backups == [today]


def test_collector_cloud_and_telegram_mocked(client, monkeypatch):
    now = int(time.time())
    monkeypatch.setenv('SHELLY_AUTH_KEY', 'mock-secret-key')
    requests = []
    def handler(request):
        requests.append(request)
        if request.url.host.endswith('.shelly.cloud'):
            assert request.method == 'POST' and request.url.path == '/device/all_status'
            return httpx.Response(200, json={'isok': True, 'data': {'devices_status': {'meter1': status(now)}}})
        assert request.url.host == 'api.telegram.org'
        return httpx.Response(200, json={'ok': True})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await collector.poll_once(http)
            with db.connect() as c:
                assert c.execute('SELECT COUNT(*) FROM samples').fetchone()[0] == 1
                config = db.settings(c) | {'telegram_enabled': True, 'telegram_chat_id': '123',
                    'telegram_token_encrypted': security.cipher().encrypt(b'123:fake').decode()}
                c.execute('UPDATE settings SET value=?', (json.dumps(config),))
                collector.condition(c, 'meter1', 'power', True, 'Test alert', now, 0)
            await collector.dispatch_notifications(http)
            await collector.dispatch_notifications(http)
    asyncio.run(run())
    assert len(requests) == 2  # cloud + one Telegram message, both mocked, no duplicate
    with db.connect() as c:
        assert c.execute('SELECT notified FROM alerts').fetchone()[0] is not None


def test_concurrent_throttle_is_atomic(client):
    request = SimpleNamespace(client=SimpleNamespace(host='concurrent-test'))
    def attempt(_):
        try:
            security.throttle(request, record=True)
            return True
        except Exception as exc:
            assert exc.status_code == 429
            return False
    with ThreadPoolExecutor(max_workers=20) as pool:
        assert sum(pool.map(attempt, range(40))) == 10


def test_throttle_records_only_failures(client):
    request = SimpleNamespace(client=SimpleNamespace(host='failure-only'))
    for _ in range(25):
        security.throttle(request)
    for _ in range(10):
        security.throttle(request, record=True)
    with pytest.raises(Exception) as error:
        security.throttle(request)
    assert error.value.status_code == 429


def test_alert_pending_reset_after_gap(client):
    now = int(time.time())
    with db.connect() as c:
        collector.ingest(c, sample(now))
        collector.condition(c, 'meter1', 'power', True, 'Test', now, 600)
        collector.ingest(c, sample(now + 3600, 1100))
        assert c.execute('SELECT COUNT(*) FROM alert_state').fetchone()[0] == 0


def test_security_headers_and_no_docs(client):
    r = client.get('/shelly/')
    assert r.status_code == 200
    assert "frame-ancestors 'none'" in r.headers['content-security-policy']
    assert r.headers['cache-control'] == 'no-store'
    asset = client.get('/shelly/static/app.js')
    assert asset.status_code == 200 and asset.headers['cache-control'] == 'no-cache' and asset.headers['etag']
    assert client.get('/docs').status_code == 404
    assert client.head('/shelly/').status_code == 200
