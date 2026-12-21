"""Kiosk production intake reuses current-shift entries; disposable SQLite only."""
import json
import time
from datetime import datetime

from app import db, production_entries, production_goods, production_items, production_kiosk, production_shifts as shifts
from app import production_inventory, production_openings, production_workflow_schema
from app.energy import TZ
from test_app import client
from test_production import seed


def kiosk_fixture(c, now):
    start = int(datetime.fromtimestamp(now, TZ).replace(minute=0, second=0, microsecond=0).timestamp()) - 3600
    day = datetime.fromtimestamp(start, TZ).date().isoformat()
    seed(c, start)
    schedule = shifts.create_schedule(c, day, datetime.fromtimestamp(start, TZ).strftime('%H:%M'), 2, 'fixture', 0, start)
    item = production_items.save_catalog(c, 'Pelet Kiosk', True)
    return day, start, schedule, item


def payload(schedule, item, **changes):
    return {
        'schedule_id': schedule['id'], 'shift_number': 1, 'operator_id': 1,
        'item_id': item['id'], 'kg': '12.5', 'request_key': 'kiosk:fixture-request-0001', **changes,
    }


def kiosk_login(client, username='operator-produksi'):
    passwords = {'admin': 'test-admin-password-long', 'viewer': 'test-viewer-password-long',
                 'operator-produksi': 'test-kiosk-password-long'}
    response = client.post('/shelly/api/kiosk/login',
                           json={'username': username, 'password': passwords[username]},
                           headers={'Origin': 'https://suryakita.biz.id'})
    if response.status_code != 200:
        return response, None
    return response, {'Origin': 'https://suryakita.biz.id', 'X-CSRF-Token': response.json()['csrf'],
                      'Content-Type': 'application/json'}


def test_kiosk_route_auth_state_and_viewer_guards(client, monkeypatch):
    fixed = time.time()
    with db.connect() as c:
        day, start, schedule, item = kiosk_fixture(c, fixed)
    monkeypatch.setattr('app.production_kiosk.clock', lambda: fixed)

    page = client.get('/shelly/kiosk')
    assert page.status_code == 200 and 'KIOSK PENCATATAN BARANG JADI' in page.text
    assert client.get('/shelly/api/production/kiosk/state').status_code == 401

    denied, headers = kiosk_login(client, 'admin')
    assert denied.status_code == 401 and headers is None
    denied, headers = kiosk_login(client, 'viewer')
    assert denied.status_code == 401 and headers is None
    assert client.get('/shelly/api/production/kiosk/state').status_code == 401

    _, headers = kiosk_login(client, 'operator-produksi')
    state = client.get('/shelly/api/production/kiosk/state').json()
    assert state['period']['start'] == start and state['period']['in_progress']
    assert state['workers'] == [{'id': 1, 'name': 'Budi'}]
    assert state['items'] == [{'id': item['id'], 'name': 'Pelet Kiosk'}] and state['recent'] == []
    assert client.get('/shelly/api/kiosk/me').json()['username'] == 'operator-produksi'


def test_kiosk_create_retry_audit_source_and_recent_limit(client, monkeypatch):
    fixed = time.time()
    with db.connect() as c:
        day, start, schedule, item = kiosk_fixture(c, fixed)
    monkeypatch.setattr('app.production_kiosk.clock', lambda: fixed)
    _, headers = kiosk_login(client)

    first = client.post('/shelly/api/production/kiosk/entries', headers=headers, json=payload(schedule, item))
    assert first.status_code == 200, first.text
    receipt = first.json()
    assert receipt['source'] == 'kiosk' and receipt['reported_by'] == 'web:operator-produksi'
    assert receipt['items'] == [{'item_id': item['id'], 'item_name': 'Pelet Kiosk', 'grams': 12500}]

    retry = client.post('/shelly/api/production/kiosk/entries', headers=headers, json=payload(schedule, item))
    assert retry.status_code == 200 and retry.json()['id'] == receipt['id']
    # An uncertain response can be retried after the original shift has ended.
    monkeypatch.setattr('app.production_kiosk.clock', lambda: fixed + 25 * 3600)
    late_retry = client.post('/shelly/api/production/kiosk/entries', headers=headers, json=payload(schedule, item))
    assert late_retry.status_code == 200 and late_retry.json()['id'] == receipt['id']
    monkeypatch.setattr('app.production_kiosk.clock', lambda: fixed)
    changed = client.post('/shelly/api/production/kiosk/entries', headers=headers,
                          json=payload(schedule, item, kg='13'))
    assert changed.status_code == 409

    for number in range(2, 8):
        response = client.post('/shelly/api/production/kiosk/entries', headers=headers,
                               json=payload(schedule, item, kg=str(number), request_key=f'kiosk:fixture-request-{number:04d}'))
        assert response.status_code == 200, response.text
    recent = client.get('/shelly/api/production/kiosk/recent?limit=5').json()['rows']
    assert len(recent) == 5 and [row['grams'] for row in recent] == [7000, 6000, 5000, 4000, 3000]
    assert all(row['source'] == 'kiosk' and len(row['items']) == 1 for row in recent)
    assert client.get('/shelly/api/production/kiosk/recent?limit=6').status_code == 422

    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 7
        # Correction changes the current source to web, but the kiosk origin remains discoverable in audit.
        c.execute("UPDATE production_shift_entries SET source='web' WHERE id=?", (receipt['id'],))
        assert receipt['id'] in [row['id'] for row in production_kiosk.recent(c, 10)]
        audit = dict(c.execute('SELECT * FROM production_entry_audit WHERE entry_id=?', (receipt['id'],)).fetchone())
        assert audit['source'] == 'kiosk' and audit['version'] == 1 and audit['after_grams'] == 12500
        assert json.loads(audit['after_items'])[0]['item_name'] == 'Pelet Kiosk'
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0] == 0


def test_kiosk_room_history_and_correction_are_scoped_and_audited(client, monkeypatch):
    fixed = time.time()
    with db.connect() as c:
        day, start, schedule, item = kiosk_fixture(c, fixed)
    monkeypatch.setattr('app.production_kiosk.clock', lambda: fixed)
    _, headers = kiosk_login(client)
    created = client.post('/shelly/api/production/kiosk/entries', headers=headers, json=payload(schedule, item)).json()

    history = client.get('/shelly/api/production/kiosk/history').json()
    assert history['room_id'] == 'RUANG-PRODUKSI-01'
    assert history['total'] == 1 and history['rows'][0]['id'] == created['id']
    corrected = client.put(f'/shelly/api/production/kiosk/entries/{created["id"]}', headers=headers,
                           json={'kg': '10.25', 'expected_version': 1, 'reason': 'Salah baca timbangan'})
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()['grams'] == 10250 and corrected.json()['version'] == 2
    assert client.put(f'/shelly/api/production/kiosk/entries/{created["id"]}', headers=headers,
                      json={'kg': '9', 'expected_version': 1, 'reason': 'Versi stale'}).status_code == 409
    with db.connect() as c:
        audits = [dict(row) for row in c.execute(
            'SELECT version,actor,source,reason,after_grams FROM production_entry_audit WHERE entry_id=? ORDER BY version',
            (created['id'],))]
        assert audits == [
            {'version': 1, 'actor': 'web:operator-produksi', 'source': 'kiosk', 'reason': '', 'after_grams': 12500},
            {'version': 2, 'actor': 'room:operator-produksi', 'source': 'web', 'reason': 'Salah baca timbangan', 'after_grams': 10250},
        ]

    # A web entry is never exposed or correctable through the room-scoped endpoints.
    with db.connect() as c:
        web = production_entries.create(c, shifts.current(c, fixed), 3000, 'web:admin', 'web', 'web-room-scope-0001',
                                        operator_id=1, items=[{'item_id': item['id'], 'kg': '3'}], now=fixed)
    assert client.get('/shelly/api/production/kiosk/history').json()['total'] == 1
    denied = client.put(f'/shelly/api/production/kiosk/entries/{web["id"]}', headers=headers,
                        json={'kg': '2', 'expected_version': 1, 'reason': 'Tidak boleh'})
    assert denied.status_code == 409 and 'bukan berasal' in denied.text


def test_kiosk_retry_cannot_claim_request_from_another_channel(client, monkeypatch):
    fixed = time.time()
    with db.connect() as c:
        day, start, schedule, item = kiosk_fixture(c, fixed)
        period = shifts.current(c, fixed)
        production_entries.create(c, period, 12500, 'web:operator-produksi', 'web', 'kiosk:fixture-request-0001',
                                  operator_id=1, items=[{'item_id': item['id'], 'kg': '12.5'}], now=fixed)
    monkeypatch.setattr('app.production_kiosk.clock', lambda: fixed)
    _, headers = kiosk_login(client)

    response = client.post('/shelly/api/production/kiosk/entries', headers=headers, json=payload(schedule, item))
    assert response.status_code == 409 and 'kanal lain' in response.text
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 1
        assert production_kiosk.recent(c) == []


def test_kiosk_rejects_wrong_shift_inactive_choices_and_missing_meter(client, monkeypatch):
    fixed = time.time()
    with db.connect() as c:
        day, start, schedule, item = kiosk_fixture(c, fixed)
        second = c.execute("INSERT INTO production_workers(name,active,updated) VALUES ('Nonaktif',0,?)", (fixed,)).lastrowid
        inactive_item = production_items.save_catalog(c, 'Pelet Nonaktif', False)
    monkeypatch.setattr('app.production_kiosk.clock', lambda: fixed)
    _, headers = kiosk_login(client)

    assert client.post('/shelly/api/production/kiosk/entries', headers=headers,
                       json=payload(schedule, item, schedule_id=schedule['id'] + 1)).status_code == 409
    assert client.post('/shelly/api/production/kiosk/entries', headers=headers,
                       json=payload(schedule, item, operator_id=second, request_key='kiosk:inactive-worker-0001')).status_code == 409
    assert client.post('/shelly/api/production/kiosk/entries', headers=headers,
                       json=payload(schedule, item, item_id=inactive_item['id'], request_key='kiosk:inactive-item-00001')).status_code == 409
    with db.connect() as c:
        c.execute("UPDATE production_config SET device='missing-meter'")
    assert client.post('/shelly/api/production/kiosk/entries', headers=headers,
                       json=payload(schedule, item, request_key='kiosk:missing-meter-000001')).status_code == 409
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 0


def test_kiosk_session_isolated_from_dashboard_and_logout_revokes_it(client, monkeypatch):
    fixed = time.time()
    with db.connect() as c:
        day, start, schedule, item = kiosk_fixture(c, fixed)
    monkeypatch.setattr('app.production_kiosk.clock', lambda: fixed)

    # A normal dashboard admin session does not authorize the kiosk API.
    dashboard = client.post('/shelly/api/login',
                            json={'username': 'admin', 'password': 'test-admin-password-long'},
                            headers={'Origin': 'https://suryakita.biz.id'})
    assert dashboard.status_code == 200
    assert client.get('/shelly/api/production/kiosk/state').status_code == 401

    _, headers = kiosk_login(client)
    assert client.get('/shelly/api/production/kiosk/state').status_code == 200
    assert client.post('/shelly/api/kiosk/logout', headers=headers, json={}).status_code == 200
    assert client.get('/shelly/api/production/kiosk/state').status_code == 401
    # Logging out of kiosk does not destroy the separate dashboard session.
    assert client.get('/shelly/api/me').status_code == 200


def test_kiosk_requires_current_shift_and_strict_payload(client, monkeypatch):
    fixed = time.time()
    with db.connect() as c:
        day, start, schedule, item = kiosk_fixture(c, fixed)
    _, headers = kiosk_login(client)
    monkeypatch.setattr('app.production_kiosk.clock', lambda: fixed + 13 * 3600)

    state = client.get('/shelly/api/production/kiosk/state').json()
    assert state['period']['shift_number'] == 2
    assert [period['shift_number'] for period in state['periods']] == [2]
    assert state['late_entry_seconds'] == 7200
    stale = client.post('/shelly/api/production/kiosk/entries', headers=headers, json=payload(schedule, item))
    assert stale.status_code == 409 and 'tidak tersedia' in stale.text
    invalid = payload(schedule, item, request_key='short')
    assert client.post('/shelly/api/production/kiosk/entries', headers=headers, json=invalid).status_code == 422
    extra = payload(schedule, item) | {'day': day}
    assert client.post('/shelly/api/production/kiosk/entries', headers=headers, json=extra).status_code == 422


def test_kiosk_accepts_only_immediately_previous_shift_during_two_hour_grace(client, monkeypatch):
    fixed = time.time()
    with db.connect() as c:
        day, start, schedule, item = kiosk_fixture(c, fixed)
    boundary = start + 12 * 3600
    monkeypatch.setattr('app.production_kiosk.clock', lambda: boundary + 30 * 60)
    _, headers = kiosk_login(client)

    state = client.get('/shelly/api/production/kiosk/state').json()
    current, previous = state['periods']
    assert current['shift_number'] == 2 and not current['late_entry']
    assert previous['shift_number'] == 1 and previous['late_entry']
    forged = payload(schedule, item, period_start=previous['start'], request_key='kiosk:late-forged-000001')
    assert client.post('/shelly/api/production/kiosk/entries', headers=headers, json=forged).status_code == 409
    late = payload(schedule, item, period_start=previous['start'], late_entry=True,
                   request_key='kiosk:late-entry-000001')
    response = client.post('/shelly/api/production/kiosk/entries', headers=headers, json=late)
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt['start'] == previous['start'] and receipt['operational_day'] == previous['day']
    with db.connect() as c:
        audit = c.execute('SELECT reason,created FROM production_entry_audit WHERE entry_id=? AND version=1',
                          (receipt['id'],)).fetchone()
        assert audit['reason'] == production_kiosk.LATE_ENTRY_REASON and audit['created'] == boundary + 30 * 60

    monkeypatch.setattr('app.production_kiosk.clock', lambda: boundary + 2 * 3600 + 1)
    expired_state = client.get('/shelly/api/production/kiosk/state').json()
    assert [period['shift_number'] for period in expired_state['periods']] == [2]
    expired = payload(schedule, item, period_start=previous['start'], late_entry=True,
                      request_key='kiosk:late-entry-expired1')
    denied = client.post('/shelly/api/production/kiosk/entries', headers=headers, json=expired)
    assert denied.status_code == 409 and '2 jam' in denied.text


def test_kiosk_late_entry_posts_stock_to_previous_operational_day(client, monkeypatch):
    fixed = time.time()
    with db.connect() as c:
        day, start, schedule, item = kiosk_fixture(c, fixed)
        production_workflow_schema.install(c)
        product = production_goods.save(c, None, 'Pelet Kiosk', 'product', 'web:admin',
                                        production_item_id=item['id'], expected_item_updated=item['updated'], unit='kg')
        assert product['production_item_id'] == item['id']
        production_openings.install(c)
        production_openings.save(c, product['id'], product['version'], day, '0',
                                 'web:admin', 'Saldo awal barang jadi')
    boundary = start + 12 * 3600
    monkeypatch.setenv('SHELLY_PRODUCTION_STOCK_AUTO', 'true')
    monkeypatch.setattr('app.production_kiosk.clock', lambda: boundary + 30 * 60)
    _, headers = kiosk_login(client)

    response = client.post('/shelly/api/production/kiosk/entries', headers=headers,
                           json=payload(schedule, item, period_start=start, late_entry=True,
                                        request_key='kiosk:late-stock-0000001'))
    assert response.status_code == 200, response.text
    with db.connect() as c:
        entry_id = response.json()['id']
        document = c.execute('SELECT day,status,linked_entry_id FROM workflow_documents WHERE linked_entry_id=?',
                             (entry_id,)).fetchone()
        assert dict(document) == {'day': day, 'status': 'posted', 'linked_entry_id': entry_id}
        assert production_inventory.balances(c)[0]['balance'] == '12.5'


def test_kiosk_late_entry_retry_keeps_original_period_after_grace(client, monkeypatch):
    fixed = time.time()
    with db.connect() as c:
        day, start, schedule, item = kiosk_fixture(c, fixed)
    boundary = start + 12 * 3600
    monkeypatch.setattr('app.production_kiosk.clock', lambda: boundary + 60)
    _, headers = kiosk_login(client)
    late = payload(schedule, item, period_start=start, late_entry=True,
                   request_key='kiosk:late-retry-0000001')
    first = client.post('/shelly/api/production/kiosk/entries', headers=headers, json=late)
    assert first.status_code == 200, first.text

    monkeypatch.setattr('app.production_kiosk.clock', lambda: boundary + 3 * 3600)
    retry = client.post('/shelly/api/production/kiosk/entries', headers=headers, json=late)
    assert retry.status_code == 200 and retry.json()['id'] == first.json()['id']
    with db.connect() as c:
        audits = c.execute('SELECT reason FROM production_entry_audit WHERE entry_id=? ORDER BY version',
                           (first.json()['id'],)).fetchall()
        assert [row['reason'] for row in audits] == [production_kiosk.LATE_ENTRY_REASON]
