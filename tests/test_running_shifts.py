"""Running-shift additions; isolated SQLite and mocked Telegram, never live input."""
from datetime import datetime

import pytest

from app import db, production, production_entries as entries, production_shifts as shifts
from app import telegram_chat_shifts as shift_ui, telegram_production as bot
from app.energy import TZ
from test_app import client, login
from test_production import seed, setup_bot, update, yesterday_start
from test_production_shifts import stamp
from test_telegram_quick import session, reply, callback
from test_telegram_items import setup, begin, add


@pytest.mark.parametrize('count,clock', [(2, '07:00'), (3, '23:45')])
def test_current_shift_half_open_boundaries_and_overnight_day(client, count, clock):
    with db.connect() as c:
        schedule = shifts.create_schedule(c, '2026-09-17', clock, count, 'fixture', 0, stamp('2026-09-17T00:00'))
        start = schedule['effective_start']; duration = 86400 // count
        with pytest.raises(production.ProductionError):
            shifts.current(c, start - 1)
        for index in range(count * 2):
            begin_at = start + index * duration
            for sent in (begin_at, begin_at + duration - 1):
                p = shifts.current(c, sent)
                assert p['start'] == begin_at and p['end'] == begin_at + duration
                assert p['day'] == datetime.fromtimestamp(begin_at, TZ).date().isoformat()
                assert p['shift_number'] == index % count + 1


def test_current_at_schedule_version_transition(client):
    with db.connect() as c:
        now = stamp('2026-09-17T00:00')
        old = shifts.create_schedule(c, '2026-09-17', '07:00', 2, 'fixture', 0, now)
        new = shifts.create_schedule(c, '2026-09-18', '19:00', 3, 'fixture', old['id'], now)
        boundary = new['effective_start']
        assert shifts.current(c, boundary - 1)['schedule_id'] == old['id']
        assert shifts.current(c, boundary)['schedule_id'] == new['id']


def test_add_running_shift_accumulates_once_and_metrics_wait_for_finish(client):
    start = yesterday_start() + 7*3600
    day = datetime.fromtimestamp(start, TZ).date().isoformat()
    with db.connect() as c:
        cfg = seed(c, start)
        shifts.create_schedule(c, day, '07:00', 2, 'fixture', 0, start)
        p, future = shifts.periods(c, day)
        # Even with a complete interval present, time itself must gate final metrics.
        c.execute('DELETE FROM energy_intervals')
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)', ('meter1', start, start+43200, 120))
        for i, grams in enumerate((100000, 250000)):
            saved = entries.create(c, p, grams, 'fixture', 'web', f'running-test-{i}', operator_id=1, now=start+i)
            assert entries.create(c, p, grams, 'fixture', 'web', f'running-test-{i}', operator_id=1, now=start+i)['id'] == saved['id']
        with pytest.raises(production.ProductionError, match='belum dimulai'):
            entries.create(c, future, 1000, 'fixture', 'web', 'future-test-01', operator_id=1, now=start+1)
        with pytest.raises(production.ProductionError, match='selesai'):
            shifts.resolve(c, day, 1, p['schedule_id'], start+1)  # legacy/posting stays closed
        report = shifts.report(c, day, cfg, now=start+1, include_legacy=False)
        row = report['rows'][0]
        assert row['kg'] == 350 and row['entry_count'] == 2 and row['kwh'] == 120
        assert row['can_input'] and row['in_progress'] and not row['finished']
        assert not report['rows'][1]['can_input']
        for obj in (row, report['summary']):
            assert obj['rp_per_kg'] is None and obj['kwh_per_kg'] is None and obj['kg_per_kwh'] is None
        assert report['summary']['in_progress_periods'] == 1
        final = shifts.report(c, day, cfg, now=start+43200, include_legacy=False)
        assert final['summary']['kg'] == 350 and final['summary']['kwh'] == 120
        assert final['summary']['rp_per_kg'] == pytest.approx(180000/350)
        assert final['summary']['in_progress_periods'] == 0


def test_manual_running_shift_option_and_future_forgery(client):
    start = yesterday_start()+7*3600; day = datetime.fromtimestamp(start, TZ).date().isoformat()
    with db.connect() as c:
        setup_bot(c, start); shifts.create_schedule(c, day, '07:00', 2, 'fixture', 0, start)
        data = {}; text, markup = shift_ui.prepare(c, data, day, start+3600)
        assert len(data['shift_options']) == 1
        assert 'berjalan' in text and 'berjalan' in markup['inline_keyboard'][0][0]['text']
        p = data['shift_options'][0]
        assert shift_ui.choose(c, data, f'shift:{data["nonce"]}:{p["schedule_id"]}:1', start+3600) == p
        with pytest.raises(production.ProductionError):
            shift_ui.choose(c, data, f'shift:{data["nonce"]}:{p["schedule_id"]}:2', start+3600)


def test_scalar_delayed_poll_and_confirmation_keep_running_shift(client):
    start = yesterday_start()+7*3600; day = datetime.fromtimestamp(start, TZ).date().isoformat()
    with db.connect() as c:
        setup_bot(c, start); shifts.create_schedule(c, day, '07:00', 2, 'fixture', 0, start)
        sent = start+43200-5
        bot.process_update(c, 'bot', update(1, '/produksi', sent-1), sent-1)
        bot.process_update(c, 'bot', update(2, '100', sent), sent+20)
        data = session(c)[1]
        assert data['start'] == start and data['automatic_shift'] == 'running-v1'
        assert 'berjalan saat pesan kg' in reply(c)['text']
        bot.process_update(c, 'bot', callback(3, data['nonce']), sent+30)
        assert c.execute('SELECT start FROM production_shift_entries').fetchone()[0] == start


def test_multi_running_shift_locks_firstkg_and_receipt_is_provisional(client):
    with db.connect() as c:
        chat, items, start = setup(c); chat.now = start+3600; begin(chat)
        add(chat, items[0]['id'], '12,5')
        first = session(c)[1].copy()
        chat.button('itadd:'); add(chat, items[1]['id'], '7,5')
        assert session(c)[1]['first_kg_at'] == first['first_kg_at']
        assert session(c)[1]['start'] == start
        chat.button('itdone:')
        assert 'sementara' in reply(c)['text'].lower()
        chat.tap('prod:'+session(c)[1]['nonce'])
        assert 'sementara' in reply(c)['text'].lower()
        assert c.execute('SELECT grams FROM production_shift_entries').fetchone()[0] == 20000


def test_pre_release_automatic_draft_keeps_period_and_description(client):
    import json
    with db.connect() as c:
        chat, items, start = setup(c); begin(chat); add(chat, items[0]['id'], '10'); chat.button('itdone:')
        data = session(c)[1]
        old_period = shifts.previous_completed(c, chat.now)
        data.update(old_period)
        data.pop('automatic_shift')
        c.execute('UPDATE telegram_sessions SET data=?', (json.dumps(data),))
        before = session(c)
        chat.tap('nav:resume')
        assert session(c) == before
        assert 'terakhir yang sudah selesai' in reply(c)['text']
        assert 'berjalan saat pesan kg' not in reply(c)['text']
        chat.tap('prod:'+data['nonce'])
        assert c.execute('SELECT start FROM production_shift_entries').fetchone()[0] == old_period['start']


def test_manual_date_flow_during_first_shift_and_overnight(client):
    with db.connect() as c:
        chat, items, start = setup(c); chat.now = start+3600
        day = datetime.fromtimestamp(start, TZ).date().isoformat()
        chat.text('/periode'); chat.text(day); chat.button('shift:')
        add(chat, items[0]['id'], '1'); chat.button('itdone:'); chat.button('prod:')
        assert c.execute('SELECT start FROM production_shift_entries').fetchone()[0] == start
        chat.now = start+18*3600
        begin(chat); add(chat, items[0]['id'], '2')
        data = session(c)[1]
        assert data['day'] == day and data['shift_number'] == 2
        assert data['start'] == start+43200


def test_running_web_api_auth_future_and_legacy_guards(client, monkeypatch):
    start = yesterday_start()+7*3600; day = datetime.fromtimestamp(start, TZ).date().isoformat()
    with db.connect() as c:
        seed(c, start); s = shifts.create_schedule(c, day, '07:00', 2, 'fixture', 0, start)
    # Freeze after auth creation, retaining real session expiry/rate-limit behavior.
    headers = login(client)
    monkeypatch.setattr(shifts.time, 'time', lambda: start+3600)
    body = {'day': day, 'shift_number': 1, 'schedule_id': s['id'], 'kg': '25', 'operator_id': 1, 'request_key': 'web-running-01'}
    url = '/shelly/api/production/shifts/entries'
    assert client.post(url, json=body).status_code == 403
    response = client.post(url, json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert client.post(url, json=body, headers=headers).json()['id'] == response.json()['id']
    future = client.post(url, json=body | {'shift_number': 2, 'request_key': 'web-future-01'}, headers=headers)
    assert future.status_code == 409 and 'belum dimulai' in future.text
    legacy = {k: v for k, v in body.items() if k != 'request_key'}
    assert client.post('/shelly/api/production/shifts/records', json=legacy, headers=headers).status_code == 409
    import csv, io
    report_csv = client.get('/shelly/api/production/export?view=shift&day='+day).text
    csv_rows = list(csv.DictReader(io.StringIO(report_csv.lstrip('\ufeff'))))
    assert csv_rows[0]['status_periode'] == 'berjalan_sementara'
    assert csv_rows[0]['Rp_per_kg'] == ''
    assert csv_rows[1]['status_periode'] == 'belum_dimulai'
    viewer = login(client, 'viewer')
    assert client.post(url, json=body, headers=viewer).status_code == 403
