import time

import pytest

from app import collector, db, security, thermo
from test_app import client, login


@pytest.fixture(autouse=True)
def no_ingest_spacing(monkeypatch):
    monkeypatch.setattr(thermo, 'MIN_INTERVAL_SECONDS', 0)
    thermo.LAST_INGEST.clear()


def register(client, device='tk4s-pabrik-1', label='Oven'):
    headers = login(client)
    r = client.post('/shelly/api/thermo/devices', json={'id': device, 'label': label}, headers=headers)
    assert r.status_code == 201
    return headers, r.json()['token']


def payload(**overrides):
    body = {'units': [
        {'id': 1, 'pv': 27, 'sv': 31, 'run': 0},
        {'id': 2, 'pv': 24, 'sv': 7, 'run': 1},
    ], 'rssi': -61, 'uptime': 120}
    return body | overrides


def ingest(client, token, body=None):
    return client.post('/shelly/api/thermo/ingest', json=payload() if body is None else body,
                       headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})


def test_admin_registers_device_and_token_is_shown_once_and_stored_hashed(client):
    headers, token = register(client)
    assert token.startswith('tk_') and len(token) >= 40
    listing = client.get('/shelly/api/thermo/devices', headers=headers).json()
    assert [d['id'] for d in listing['devices']] == ['tk4s-pabrik-1']
    assert 'token' not in listing['devices'][0] and 'token_hash' not in listing['devices'][0]
    with db.connect() as c:
        stored = c.execute('SELECT token_hash FROM thermo_devices').fetchone()[0]
    assert stored == security.token_hash(token) and token not in stored
    assert client.post('/shelly/api/thermo/devices', json={'id': 'tk4s-pabrik-1'}, headers=headers).status_code == 409
    assert client.post('/shelly/api/thermo/devices', json={'id': 'Bad ID!'}, headers=headers).status_code == 422


def test_device_admin_is_admin_only(client):
    register(client)
    viewer = login(client, 'viewer')
    assert client.get('/shelly/api/thermo/devices', headers=viewer).status_code == 403
    assert client.post('/shelly/api/thermo/devices', json={'id': 'other-device'}, headers=viewer).status_code == 403


def test_ingest_rejects_missing_wrong_deactivated_and_rotated_tokens(client):
    headers, token = register(client)
    assert client.post('/shelly/api/thermo/ingest', json=payload(), headers={'Content-Type': 'application/json'}).status_code == 401
    assert ingest(client, 'tk_wrong').status_code == 401
    assert ingest(client, token).status_code == 204
    rotated = client.post('/shelly/api/thermo/devices/tk4s-pabrik-1/token', headers=headers).json()['token']
    assert rotated != token
    assert ingest(client, token).status_code == 401
    assert ingest(client, rotated).status_code == 204
    r = client.post('/shelly/api/thermo/devices/tk4s-pabrik-1/active', json={'active': False}, headers=headers)
    assert r.status_code == 200
    assert ingest(client, rotated).status_code == 401
    assert client.post('/shelly/api/thermo/devices/missing-dev/token', headers=headers).status_code == 404


def test_repeated_bad_tokens_are_throttled(client):
    register(client)
    security.ATTEMPTS.clear()
    codes = [ingest(client, 'tk_wrong').status_code for _ in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429


def test_ingest_updates_dashboard_and_history_sample(client):
    headers, token = register(client)
    assert ingest(client, token).status_code == 204
    data = client.get('/shelly/api/thermo/dashboard', headers=headers).json()
    device = data['devices'][0]
    assert device['id'] == 'tk4s-pabrik-1' and device['stale'] is False and device['rssi'] == -61
    units = {u['unit']: u for u in device['units']}
    assert (units[1]['pv'], units[1]['sv'], units[1]['run']) == (27, 31, 0)
    assert (units[2]['pv'], units[2]['sv'], units[2]['run']) == (24, 7, 1)
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM thermo_samples').fetchone()[0] == 2


def test_failed_modbus_reads_are_stored_as_null_not_last_value(client):
    headers, token = register(client)
    assert ingest(client, token).status_code == 204
    body = payload(units=[{'id': 1, 'pv': 99, 'sv': 99, 'run': 0, 'pv_ok': False, 'sv_ok': False, 'run_ok': False},
                          {'id': 2, 'pv': 25, 'sv': 7, 'run': 1}])
    assert ingest(client, token, body).status_code == 204
    units = {u['unit']: u for u in client.get('/shelly/api/thermo/dashboard', headers=headers).json()['devices'][0]['units']}
    assert units[1]['pv'] is None and units[1]['sv'] is None and units[1]['run'] is None
    assert units[1]['last_good'] is not None
    assert units[2]['pv'] == 25
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM thermo_samples WHERE unit=1 AND pv IS NULL').fetchone()[0] == 1


@pytest.mark.parametrize('body', [
    {'units': []},
    {'units': [{'id': 3, 'pv': 20, 'sv': 20, 'run': 0}]},
    {'units': [{'id': 1, 'pv': 20, 'sv': 20, 'run': 0}, {'id': 1, 'pv': 21, 'sv': 20, 'run': 0}]},
    {'units': [{'id': 1, 'pv': 5000, 'sv': 20, 'run': 0}]},
    {'units': [{'id': 1, 'pv': 20, 'sv': 20, 'run': 2}]},
    {'units': [{'id': 1, 'pv': 20, 'sv': 20, 'run': 0}], 'rssi': 'kuat'},
])
def test_ingest_validates_payload_without_writing(client, body):
    _, token = register(client)
    assert ingest(client, token, body).status_code == 422
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM thermo_samples').fetchone()[0] == 0
        assert c.execute('SELECT last_seen FROM thermo_devices').fetchone()[0] is None


def test_ingest_rejects_non_finite_numbers(client):
    _, token = register(client)
    raw = '{"units":[{"id":1,"pv":NaN,"sv":20,"run":0}]}'
    r = client.post('/shelly/api/thermo/ingest', content=raw,
                    headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
    assert r.status_code == 422


def test_ingest_uses_server_time_and_ignores_device_clock(client):
    _, token = register(client)
    before = time.time()
    assert ingest(client, token, payload(ts=1)).status_code == 204
    with db.connect() as c:
        ts = c.execute('SELECT MIN(ts) FROM thermo_samples').fetchone()[0]
    assert before - 1 <= ts <= time.time() + 1


def test_ingest_spacing_returns_429(client, monkeypatch):
    _, token = register(client)
    monkeypatch.setattr(thermo, 'MIN_INTERVAL_SECONDS', 2)
    thermo.LAST_INGEST.clear()
    assert ingest(client, token).status_code == 204
    assert ingest(client, token).status_code == 429
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM thermo_samples').fetchone()[0] == 2


def test_dashboard_marks_old_data_stale(client):
    headers, token = register(client)
    assert ingest(client, token).status_code == 204
    with db.connect() as c:
        c.execute('UPDATE thermo_devices SET last_seen=?', (time.time() - 600,))
    device = client.get('/shelly/api/thermo/dashboard', headers=headers).json()['devices'][0]
    assert device['stale'] is True and device['age_seconds'] >= 600


def test_dashboard_empty_before_first_ingest_and_hides_inactive(client):
    headers, token = register(client)
    device = client.get('/shelly/api/thermo/dashboard', headers=headers).json()['devices'][0]
    assert device['stale'] is True and device['age_seconds'] is None and device['units'] == []
    client.post('/shelly/api/thermo/devices/tk4s-pabrik-1/active', json={'active': False}, headers=headers)
    assert client.get('/shelly/api/thermo/dashboard', headers=headers).json()['devices'] == []


def test_read_endpoints_follow_monitoring_roles(client):
    register(client)
    client.cookies.clear()
    assert client.get('/shelly/api/thermo/dashboard').status_code == 401
    assert client.get('/shelly/api/thermo/dashboard', headers=login(client, 'viewer')).status_code == 200
    inventory = login(client, 'inventory-control')
    assert client.get('/shelly/api/thermo/dashboard', headers=inventory).status_code == 403
    assert client.get('/shelly/api/thermo/history', headers=inventory).status_code == 403


def seed_samples(device, now, rows):
    with db.connect() as c:
        c.executemany('INSERT INTO thermo_samples(device,unit,ts,pv,sv,run) VALUES (?,?,?,?,?,?)',
                      [(device, unit, now - age, pv, sv, 0) for unit, age, pv, sv in rows])


def test_history_buckets_average_and_exclude_null(client):
    headers, _ = register(client)
    now = time.time()
    base = int(now // 300) * 300 - 600
    with db.connect() as c:
        c.executemany('INSERT INTO thermo_samples(device,unit,ts,pv,sv,run) VALUES (?,?,?,?,?,?)', [
            ('tk4s-pabrik-1', 1, base + 10, 20, 30, 0), ('tk4s-pabrik-1', 1, base + 20, 30, 30, 0),
            ('tk4s-pabrik-1', 1, base + 30, None, None, None), ('tk4s-pabrik-1', 2, base + 10, 50, 60, 0),
            ('tk4s-pabrik-1', 1, base + 400, 40, 30, 0)])
    data = client.get('/shelly/api/thermo/history?period=24h&device=tk4s-pabrik-1', headers=headers).json()
    assert data['device'] == 'tk4s-pabrik-1' and data['bucket_seconds'] == 300
    first = data['units']['1']
    assert [p['ts'] for p in first] == [base, base + 300]
    assert first[0]['pv'] == 25 and first[0]['sv'] == 30 and first[1]['pv'] == 40
    assert data['units']['2'][0]['pv'] == 50
    one = client.get('/shelly/api/thermo/history?device=tk4s-pabrik-1&unit=2', headers=headers).json()
    assert list(one['units']) == ['2']


def test_history_defaults_to_first_device_and_validates_input(client):
    headers, _ = register(client)
    assert client.get('/shelly/api/thermo/history', headers=headers).json()['device'] == 'tk4s-pabrik-1'
    assert client.get('/shelly/api/thermo/history?device=nope', headers=headers).status_code == 404
    assert client.get('/shelly/api/thermo/history?period=1y', headers=headers).status_code == 422
    assert client.get('/shelly/api/thermo/history?unit=3', headers=headers).status_code == 422


def test_history_period_limits_window_and_bucket_size(client):
    headers, _ = register(client)
    now = time.time()
    seed_samples('tk4s-pabrik-1', now, [(1, 3600, 20, 30), (1, 2 * 86400, 80, 30), (1, 20 * 86400, 90, 30)])
    day = client.get('/shelly/api/thermo/history?period=24h', headers=headers).json()
    week = client.get('/shelly/api/thermo/history?period=7d', headers=headers).json()
    month = client.get('/shelly/api/thermo/history?period=30d', headers=headers).json()
    assert [day['bucket_seconds'], week['bucket_seconds'], month['bucket_seconds']] == [300, 1800, 7200]
    assert len(day['units']['1']) == 1 and len(week['units']['1']) == 2 and len(month['units']['1']) == 3


def test_housekeeping_prunes_samples_older_than_400_days(client):
    register(client)
    now = time.time()
    seed_samples('tk4s-pabrik-1', now, [(1, 401 * 86400, 20, 30), (1, 399 * 86400, 21, 30), (1, 10, 22, 30)])
    collector.housekeeping(now)
    with db.connect() as c:
        assert [r[0] for r in c.execute('SELECT pv FROM thermo_samples ORDER BY ts')] == [21, 22]


def unit_map(client, headers):
    return {u['unit']: u for u in client.get('/shelly/api/thermo/dashboard', headers=headers).json()['devices'][0]['units']}


def test_heater_current_is_stored_and_shown(client):
    headers, token = register(client)
    body = payload(units=[{'id': 1, 'pv': 27, 'sv': 31, 'run': 0, 'current_a': 12.3},
                          {'id': 2, 'pv': 24, 'sv': 7, 'run': 1}])
    assert ingest(client, token, body).status_code == 204
    units = unit_map(client, headers)
    assert units[1]['current_a'] == 12.3 and units[2]['current_a'] is None
    with db.connect() as c:
        assert c.execute('SELECT current_a FROM thermo_samples WHERE unit=1').fetchone()[0] == 12.3


def test_failed_current_read_is_null_not_last_value(client):
    headers, token = register(client)
    good = payload(units=[{'id': 1, 'pv': 27, 'sv': 31, 'run': 0, 'current_a': 12.3}])
    bad = payload(units=[{'id': 1, 'pv': 27, 'sv': 31, 'run': 0, 'current_a': 99.0, 'current_ok': False}])
    assert ingest(client, token, good).status_code == 204
    assert ingest(client, token, bad).status_code == 204
    assert unit_map(client, headers)[1]['current_a'] is None


def test_payload_without_current_still_accepted_and_clears_value(client):
    headers, token = register(client)
    assert ingest(client, token, payload(units=[{'id': 1, 'pv': 27, 'sv': 31, 'run': 0, 'current_a': 5.0}])).status_code == 204
    assert ingest(client, token, payload(units=[{'id': 1, 'pv': 27, 'sv': 31, 'run': 0}])).status_code == 204
    assert unit_map(client, headers)[1]['current_a'] is None


@pytest.mark.parametrize('value', [-0.1, 100.1, 'banyak'])
def test_current_out_of_range_is_rejected(client, value):
    _, token = register(client)
    body = payload(units=[{'id': 1, 'pv': 27, 'sv': 31, 'run': 0, 'current_a': value}])
    assert ingest(client, token, body).status_code == 422


def test_history_averages_current_and_keeps_points_with_only_current(client):
    headers, _ = register(client)
    base = int(time.time() // 300) * 300 - 600
    with db.connect() as c:
        c.executemany('INSERT INTO thermo_samples(device,unit,ts,pv,sv,run,current_a) VALUES (?,?,?,?,?,?,?)', [
            ('tk4s-pabrik-1', 1, base + 10, 20, 30, 0, 10.0), ('tk4s-pabrik-1', 1, base + 20, 30, 30, 0, 20.0),
            ('tk4s-pabrik-1', 1, base + 400, None, None, None, 7.0)])
    points = client.get('/shelly/api/thermo/history?device=tk4s-pabrik-1&unit=1', headers=headers).json()['units']['1']
    assert [p['current_a'] for p in points] == [15.0, 7.0] and points[1]['pv'] is None


def test_current_columns_are_added_to_existing_databases_idempotently(client):
    with db.connect() as c:
        for table in ('thermo_units', 'thermo_samples'):
            c.execute(f'ALTER TABLE {table} DROP COLUMN current_a')
        assert 'current_a' not in {r[1] for r in c.execute('PRAGMA table_info(thermo_samples)')}
        c.execute("INSERT INTO thermo_devices(id,token_hash,created) VALUES ('old-dev','h',1)")
        c.execute("INSERT INTO thermo_samples(device,unit,ts,pv,sv,run) VALUES ('old-dev',1,5,20,30,0)")
    db.initialize(); db.initialize()
    with db.connect() as c:
        for table in ('thermo_units', 'thermo_samples'):
            assert 'current_a' in {r[1] for r in c.execute(f'PRAGMA table_info({table})')}
        assert c.execute('SELECT pv,current_a FROM thermo_samples WHERE device="old-dev"').fetchone()[:] == (20, None)
