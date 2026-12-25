"""Multiple independent inputs, one energy window. Disposable SQLite only."""
import csv
import io
import json
from datetime import datetime, timedelta

import pytest

from app import db, production, production_items, production_shifts as shifts
from app.energy import TZ
from test_app import client, login
from test_production import seed, yesterday_start


def fixture(c):
    start = yesterday_start() + 7*3600
    day = datetime.fromtimestamp(start, TZ).date().isoformat()
    cfg = seed(c, start)
    s = shifts.create_schedule(c, day, '07:00', 2, 'admin', 0, start)
    c.execute('DELETE FROM energy_intervals')
    c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)', ('meter1', start, start+43200, 80))
    return day, start, s, cfg


def submit(client, headers, day, sid, kg, key):
    return client.post('/shelly/api/production/shifts/entries', headers=headers, json={
        'day':day, 'schedule_id':sid, 'shift_number':1, 'kg':kg, 'operator_id':1, 'request_key':key})


def test_two_inputs_retry_correction_cancellation_and_csv(client):
    with db.connect() as c:
        day, start, s, cfg = fixture(c)
    headers = login(client)
    first = submit(client, headers, day, s['id'], '100', 'first-input-key-01')
    assert first.status_code == 200, first.text
    second = submit(client, headers, day, s['id'], '150', 'second-input-key-02')
    assert second.status_code == 200, second.text
    assert first.json()['id'] != second.json()['id']
    retry = submit(client, headers, day, s['id'], '100', 'first-input-key-01')
    assert retry.json()['id'] == first.json()['id']
    assert submit(client, headers, day, s['id'], '200', 'first-input-key-01').status_code == 409
    path = f'/shelly/api/production/report?day={day}&view=shift'
    report = client.get(path).json()
    row = report['rows'][0]
    assert row['kg'] == 250 and row['kwh'] == 80 and row['entry_count'] == 2
    assert row['rp_per_kg'] == 480 and report['summary']['reported_periods'] == 1
    exported = list(csv.DictReader(io.StringIO(client.get(f'/shelly/api/production/export?day={day}&view=shift').text.lstrip('\ufeff'))))
    assert len(exported) == 2 and float(exported[0]['produk_jadi_kg']) == 250
    history = client.get('/shelly/api/production/history').json()
    assert history['total'] == 2 and len({r['record_ref'] for r in history['rows']}) == 2
    one = first.json()['id']
    corrected = client.put(f'/shelly/api/production/shifts/entries/{one}', headers=headers,
                           json={'day':day,'schedule_id':s['id'],'shift_number':1,
                                 'kg':'80','operator_id':1,'expected_version':1,'reason':'Koreksi timbangan'})
    assert corrected.status_code == 200, corrected.text
    assert client.get(path).json()['rows'][0]['kg'] == 230
    assert client.put(f'/shelly/api/production/shifts/entries/{one}', headers=headers,
                      json={'day':day,'schedule_id':s['id'],'shift_number':1,
                            'kg':'90','expected_version':1,'reason':'Versi lama'}).status_code == 409
    two = second.json()['id']
    cancelled = client.post(f'/shelly/api/production/shifts/entries/{two}/cancel', headers=headers,
                            json={'expected_version':1,'reason':'Input salah'})
    assert cancelled.status_code == 200, cancelled.text
    row = client.get(path).json()['rows'][0]
    assert row['kg'] == 80 and row['kwh'] == 80 and row['entry_count'] == 1
    assert len(client.get(f'/shelly/api/production/shifts/entries/{one}/audit').json()) == 2
    # Retry after cancellation must not revive or add the entry.
    assert submit(client, headers, day, s['id'], '150', 'second-input-key-02').json()['status'] == 'cancelled'
    assert client.get('/shelly/api/production/history').json()['total'] == 2


def test_existing_shift_is_one_contribution_and_legacy_untouched(client):
    with db.connect() as c:
        day, start, s, cfg = fixture(c)
        old = shifts.save(c, shifts.resolve(c, day, 1, s['id']), 50000, 'legacy', 'web', operator_id=1)
        original = [tuple(r) for r in c.execute('SELECT * FROM production_audit')]
    headers = login(client)
    assert submit(client, headers, day, s['id'], '150', 'new-after-legacy-1').status_code == 200
    row = client.get(f'/shelly/api/production/report?day={day}&view=shift').json()['rows'][0]
    assert row['kg'] == 200 and row['kwh'] == 80 and row['entry_count'] == 2
    with db.connect() as c:
        assert dict(c.execute('SELECT * FROM production_hours').fetchone()) == old
        assert [tuple(r) for r in c.execute('SELECT * FROM production_audit')] == original
    db.initialize(); db.initialize()
    with db.connect() as c:
        assert dict(c.execute('SELECT * FROM production_hours').fetchone()) == old
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 1
        assert not c.execute('PRAGMA foreign_key_check').fetchall()


def test_entry_permissions_and_invalid_period(client):
    with db.connect() as c:
        day, start, s, cfg = fixture(c)
    headers = login(client, 'viewer')
    assert submit(client, headers, day, s['id'], '10', 'viewer-key-000000').status_code == 403
    headers = login(client, 'inventory-control')
    created = submit(client, headers, day, s['id'], '10', 'inventory-key-0001')
    assert created.status_code == 200
    assert created.json()['actor'] == 'web:inventory-control'
    assert client.put(f'/shelly/api/production/shifts/entries/{created.json()["id"]}', headers=headers, json={
        'day': day, 'schedule_id': s['id'], 'shift_number': 1, 'kg': '12', 'operator_id': 1,
        'expected_version': 1, 'reason': 'Koreksi inventory control',
    }).status_code == 200
    assert client.post(f'/shelly/api/production/shifts/entries/{created.json()["id"]}/cancel', headers=headers,
                       json={'expected_version': 2, 'reason': 'Blocked cancellation'}).status_code == 403
    config = client.get('/shelly/api/production/config').json()
    assert config.keys() == {'workers', 'items', 'items_required'}
    assert 'telegram_id' not in json.dumps(config)
    assert client.put('/shelly/api/production/config', json={'enabled': False, 'device': ''}, headers=headers).status_code == 403
    assert client.put('/shelly/api/production/workers', json={'name': 'Blocked master edit'}, headers=headers).status_code == 403
    headers = login(client)
    assert submit(client, {}, day, s['id'], '10', 'no-csrf-key-00000').status_code == 403
    assert submit(client, headers, day, 9999, '10', 'bad-schedule-key0').status_code == 409
    assert submit(client, headers, day, s['id'], '10', '').status_code == 422
    assert submit(client, headers, day, s['id'], '-10', 'bad-kg-key-00000').status_code == 409


def test_admin_can_move_entry_to_another_date_and_shift_with_audit(client, monkeypatch):
    with db.connect() as c:
        day, start, schedule, cfg = fixture(c)
    headers = login(client)
    created = submit(client, headers, day, schedule['id'], '100', 'move-date-input-01').json()
    target_day = (datetime.fromtimestamp(start, TZ).date() + timedelta(days=1)).isoformat()
    with db.connect() as c:
        target = shifts.periods(c, target_day)[0]
    monkeypatch.setattr(shifts.time, 'time', lambda: target['start'] + 3600)
    moved = client.put(f'/shelly/api/production/shifts/entries/{created["id"]}', headers=headers, json={
        'day': target_day, 'schedule_id': target['schedule_id'], 'shift_number': target['shift_number'],
        'kg': '100', 'operator_id': 1, 'expected_version': 1, 'reason': 'Tanggal input sebelumnya salah'})
    assert moved.status_code == 200, moved.text
    assert moved.json()['id'] == created['id'] and moved.json()['start'] == target['start']
    assert moved.json()['operational_day'] == target_day and moved.json()['version'] == 2
    with db.connect() as c:
        current = dict(c.execute('SELECT * FROM production_shift_entries WHERE id=?', (created['id'],)).fetchone())
        assert all(current[key] == created[key] for key in ('device', 'reported_by', 'created', 'request_key', 'request_fingerprint'))
        assert shifts.report(c, day, cfg, include_legacy=False)['summary']['reported_periods'] == 0
        assert shifts.report(c, target_day, cfg, now=target['start'] + 3600, include_legacy=False)['summary']['kg'] == 100
    audit = client.get(f'/shelly/api/production/shifts/entries/{created["id"]}/audit').json()
    change = audit[0]
    assert json.loads(change['before_period'])['day'] == day
    assert json.loads(change['after_period']) == {
        'day': target_day, 'start': target['start'], 'end': target['end'],
        'schedule_id': target['schedule_id'], 'shift_number': target['shift_number']}
    history = client.get(f'/shelly/api/production/history?start_day={target_day}&end_day={target_day}').json()
    assert history['total'] == 1 and history['rows'][0]['entry_id'] == created['id']


def test_entry_move_requires_complete_started_period_and_matching_meter(client, monkeypatch):
    from app import production_entries as entries
    with db.connect() as c:
        day, start, schedule, cfg = fixture(c)
        source = shifts.resolve(c, day, 1, schedule['id'])
        original = entries.create(c, source, 1000, 'web:admin', 'web', 'move-guard-source', operator_id=1)
        target_day = (datetime.fromtimestamp(start, TZ).date() + timedelta(days=1)).isoformat()
        target = shifts.periods(c, target_day)[0]
        destination = entries.create(c, target, 1000, 'web:other', 'web', 'move-guard-target', operator_id=1,
                                     now=target['start'] + 3600)
        c.execute("UPDATE production_shift_entries SET device='other-meter' WHERE id=?", (destination['id'],))
        with pytest.raises(production.ProductionError, match='Meter'):
            entries.revise(c, original['id'], 1000, 'web:admin', 1, 'Pindahkan tanggal input',
                           period=target, now=target['start'] + 3600)
        assert entries.get(c, original['id'])['start'] == source['start']
        assert len(c.execute('SELECT * FROM production_entry_audit WHERE entry_id=?', (original['id'],)).fetchall()) == 1
    headers = login(client)
    partial = client.put(f'/shelly/api/production/shifts/entries/{original["id"]}', headers=headers, json={
        'day': target_day, 'kg': '1', 'expected_version': 1, 'reason': 'Periode belum lengkap'})
    assert partial.status_code == 422
    monkeypatch.setattr(shifts.time, 'time', lambda: target['start'] - 1)
    future = client.put(f'/shelly/api/production/shifts/entries/{original["id"]}', headers=headers, json={
        'day': target_day, 'schedule_id': target['schedule_id'], 'shift_number': target['shift_number'],
        'kg': '1', 'expected_version': 1, 'reason': 'Periode belum dimulai'})
    assert future.status_code == 409 and 'belum dimulai' in future.text


def test_entry_move_rejects_overlapping_legacy_period(client):
    from app import production_entries as entries
    with db.connect() as c:
        day, start, schedule, cfg = fixture(c)
        source = shifts.resolve(c, day, 1, schedule['id'])
        original = entries.create(c, source, 1000, 'web:admin', 'web', 'move-overlap-source', operator_id=1)
        target = shifts.periods(c, (datetime.fromtimestamp(start, TZ).date() + timedelta(days=1)).isoformat())[0]
        c.execute('''INSERT INTO production_hours(start,device,grams,version,actor,source,updated,operator_id,operator_name,
                     reported_by,period_end,schedule_id,shift_number,operational_day,status)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                  (target['start'] + 3600, 'meter1', 1000, 1, 'fixture', 'web', 0, 1, 'Fixture', 'fixture',
                   target['start'] + 7200, None, None, target['day'], 'active'))
        with pytest.raises(production.ProductionError, match='bertumpang tindih'):
            entries.revise(c, original['id'], 1000, 'web:admin', 1, 'Pindahkan tanggal input',
                           period=target, now=target['start'] + 3600)
        assert entries.get(c, original['id'])['start'] == source['start']


def test_period_audit_migration_preserves_existing_rows(client):
    from app import production_entries as entries
    with db.connect() as c:
        day, start, schedule, cfg = fixture(c)
        period = shifts.resolve(c, day, 1, schedule['id'])
        entry = entries.create(c, period, 1000, 'web:admin', 'web', 'period-audit-migration', operator_id=1)
    with db.connect() as c:
        c.execute('PRAGMA foreign_keys=OFF')
        c.execute('ALTER TABLE production_entry_audit RENAME TO previous_entry_audit')
        c.execute('''CREATE TABLE production_entry_audit (
            id INTEGER PRIMARY KEY, entry_id INTEGER NOT NULL REFERENCES production_shift_entries(id),
            version INTEGER NOT NULL, before_grams INTEGER, after_grams INTEGER NOT NULL,
            before_operator_id INTEGER, before_operator_name TEXT, after_operator_id INTEGER, after_operator_name TEXT,
            before_items TEXT NOT NULL, after_items TEXT NOT NULL, before_status TEXT, after_status TEXT NOT NULL,
            actor TEXT NOT NULL, source TEXT NOT NULL, reason TEXT NOT NULL, created REAL NOT NULL,
            UNIQUE(entry_id,version))''')
        columns = ('id','entry_id','version','before_grams','after_grams','before_operator_id','before_operator_name',
                   'after_operator_id','after_operator_name','before_items','after_items','before_status','after_status',
                   'actor','source','reason','created')
        names = ','.join(columns)
        c.execute(f'INSERT INTO production_entry_audit({names}) SELECT {names} FROM previous_entry_audit')
        c.execute('DROP TABLE previous_entry_audit')
    db.initialize(); db.initialize()
    with db.connect() as c:
        columns = {row['name'] for row in c.execute('PRAGMA table_info(production_entry_audit)')}
        audit = dict(c.execute('SELECT * FROM production_entry_audit WHERE entry_id=?', (entry['id'],)).fetchone())
        assert {'before_period', 'after_period'} <= columns
        assert audit['before_period'] is None and audit['after_period'] is None
        assert c.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert not c.execute('PRAGMA foreign_key_check').fetchall()


def test_own_history_multiple_reporters_and_item_filters(client):
    from app import production_entries as entries
    with db.connect() as c:
        day, start, s, cfg = fixture(c)
        item = production_items.save_catalog(c, 'Pelet A', True)
        p = shifts.resolve(c, day, 1, s['id'])
        for who, key in [('123','reporter-one-key'), ('456','reporter-two-key')]:
            entries.create(c,p,1000,f'telegram:{who} (Name)','telegram',key,operator_id=1,
                           items=[{'item_id':item['id'],'grams':1000}])
        history = production_items.history(c,day,day,reporter_id='123',item_id=item['id'])
        assert history['total'] == 1 and history['rows'][0]['reported_by'].startswith('telegram:123 ')
        assert history['rows'][0]['items'][0]['item_name'] == 'Pelet A'
        assert production_items.history(c,day,day,item_id=9999)['total'] == 0
        assert shifts.report(c,day,cfg,include_legacy=False)['rows'][0]['items'][0]['grams'] == 2000


def test_history_totals_cover_every_page_and_skip_cancelled_input(client):
    with db.connect() as c:
        day, start, s, cfg = fixture(c)
        previous = shifts.save(c, shifts.resolve(c, day, 1, s['id']), 50000, 'legacy', 'web', operator_id=1)
    assert previous
    headers = login(client)
    submit(client, headers, day, s['id'], '100', 'totals-input-key-1')
    gone = submit(client, headers, day, s['id'], '30.5', 'totals-input-key-2').json()['id']
    path = f'/shelly/api/production/history?start_day={day}&end_day={day}'
    assert client.get(path + '&limit=1').json()['totals'] == {
        'days': [{'day': day, 'grams': 180500, 'entries': 3}], 'grams': 180500, 'entries': 3}
    client.post(f'/shelly/api/production/shifts/entries/{gone}/cancel', headers=headers,
                json={'expected_version': 1, 'reason': 'Input salah'})
    data = client.get(path).json()
    assert data['total'] == 3 and data['totals']['grams'] == 150000 and data['totals']['entries'] == 2
    assert client.get(path + '&status=cancelled').json()['totals'] == {'days': [], 'grams': 0, 'entries': 0}
    assert client.get(path + '&operator_id=999').json()['totals']['days'] == []
