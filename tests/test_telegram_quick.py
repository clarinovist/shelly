"""Quick Telegram kg intake; only isolated SQLite and mocked Telegram transport."""
import asyncio
import json
from datetime import datetime

import httpx
import pytest

from app import db, production, security, telegram_production as bot
from app.energy import TZ
from test_app import client, login, sample
from test_production import setup_bot, update, yesterday_start
from app import collector


def session(c):
    row = c.execute("SELECT * FROM telegram_sessions WHERE bot='bot' AND user_id='123'").fetchone()
    return (row['stage'], json.loads(row['data']), row['expires']) if row else None


def reply(c):
    return json.loads(c.execute('SELECT payload FROM telegram_outbox ORDER BY id DESC LIMIT 1').fetchone()[0])['body']


def callback(uid, nonce, action='prod', user=123):
    return {'update_id': uid, 'callback_query': {'id': f'cb{uid}', 'from': {'id': user},
            'data': f'{action}:{nonce}', 'message': {'chat': {'type': 'private', 'id': user}}}}


def count(c, table='production_hours'):
    return c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]


def setup_quick(c, select=True):
    now = yesterday_start() + 15 * 3600 + 300
    start = now - 3900  # 14:00–15:00 WIB; sent at 15:05.
    c.execute('BEGIN IMMEDIATE')
    setup_bot(c, start)
    c.execute('INSERT OR IGNORE INTO production_workers(id,name,active,updated) VALUES (1,?,1,?)', ('Operator Mesin', now))
    if select:
        # Quick-intake cases start with the admin-linked identity in a draft.
        # End-to-end automatic identity routing is exercised separately.
        data = {'operator_id': 1, 'operator_name': c.execute('SELECT name FROM production_workers WHERE id=1').fetchone()[0], 'nonce': 'selected-worker'}
        c.execute('INSERT INTO telegram_sessions VALUES (?,?,?,?,?)', ('bot', '123', 'quick_kg', json.dumps(data), now + 900))
    return now, start


@pytest.mark.parametrize('sent,expected', [
    ('2026-09-16T15:05:00', '2026-09-16T14:00:00'),
    ('2026-09-16T15:00:00', '2026-09-16T14:00:00'),
    ('2026-09-16T14:59:59', '2026-09-16T13:00:00'),
    ('2026-09-16T00:05:00', '2026-09-15T23:00:00'),
    ('2027-01-01T00:00:00', '2026-12-31T23:00:00'),
    ('2028-03-01T00:00:00', '2028-02-29T23:00:00'),
])
def test_previous_completed_wib_hour(sent, expected):
    stamp = datetime.fromisoformat(sent).replace(tzinfo=TZ).timestamp()
    expected_stamp = datetime.fromisoformat(expected).replace(tzinfo=TZ).timestamp()
    assert bot.previous_completed_hour(stamp) == expected_stamp


@pytest.mark.parametrize('text,grams', [('1000', 1000000), ('1000,5', 1000500), ('1000.125', 1000125), ('123456,789', 123456789), ('0', 0)])
def test_direct_kg_requires_confirmation_and_matches_dashboard(client, text, grams):
    with db.connect() as c:
        now, start = setup_quick(c)
        bot.process_update(c, 'bot', update(1, text, now), now)
        stage, data, expires = session(c)
        assert stage == 'confirm' and data['start'] == start and data['grams'] == grams
        assert data['automatic'] and expires == now + 900
        assert count(c) == 0 and count(c, 'production_audit') == 0
        body = reply(c)
        assert '14:00–15:00 WIB' in body['text'] and 'Periode otomatis' in body['text']
        assert text.replace('.', ',') + ' kg' in body['text']  # No rounding of the confirmed amount.
        buttons = [b for row in body['reply_markup']['inline_keyboard'] for b in row]
        assert [b['text'] for b in buttons] == ['Konfirmasi & simpan', 'Ubah periode', 'Batal', 'Menu']
        assert all(len(b['callback_data'].encode()) <= 64 for b in buttons)
        cb = callback(2, data['nonce'])
        bot.process_update(c, 'bot', cb, now + 10)
        bot.process_update(c, 'bot', cb, now + 11)
        bot.process_update(c, 'bot', callback(3, data['nonce']), now + 12)
        assert count(c) == 1 and count(c, 'production_audit') == 1
        record = c.execute('SELECT * FROM production_hours').fetchone()
        assert record['start'] == start and record['grams'] == grams and record['source'] == 'telegram'
        assert record['actor'] == 'telegram:123 (Operator)' and session(c) is None
    # Telegram and website use the same report, without a second web write.
    login(client, 'viewer')
    day = datetime.fromtimestamp(start, TZ).date().isoformat()
    result = client.get('/shelly/api/production/report?day=' + day).json()
    row = result['rows'][14]
    assert row['kg'] == grams / 1000 and row['kwh'] == 80 and row['cost'] == 120000
    assert row['rp_per_kg'] == (120000 / (grams / 1000) if grams else None)


@pytest.mark.parametrize('invalid', ['-1', '1000001', '0.0001', '1.000,5', '1e3', '1000 kg', 'halo'])
def test_invalid_kg_does_not_create_draft_or_report(client, invalid):
    with db.connect() as c:
        now, _ = setup_quick(c)
        bot.process_update(c, 'bot', update(1, invalid, now), now)
        assert session(c)[0] == 'quick_kg' and count(c) == 0
        assert session(c)[1]['operator_id'] == 1
        assert 'kg' in reply(c)['text'] or 'Berat' in reply(c)['text']


def test_command_uses_kg_message_time_and_confirmation_does_not_move_hour(client):
    with db.connect() as c:
        now, start = setup_quick(c, select=False)
        bot.process_update(c, 'bot', update(1, '/produksi', now - 600), now - 600)
        assert session(c)[0] == 'quick_kg'
        # The early draft expired. Reopen with the same linked identity before kg.
        sent = now + 54 * 60
        bot.process_update(c, 'bot', update(2, '/produksi', sent - 60), sent - 60)
        worker_id = session(c)[1]['operator_id']
        assert session(c)[0] == 'quick_kg'
        # Message arrives just before 16:00, processed after 16:00.
        bot.process_update(c, 'bot', update(4, '500', sent), sent + 120)
        data = session(c)[1]
        assert data['operator_id'] == worker_id
        assert data['start'] == start  # 14:00, not polling hour or the early /produksi hour.
        bot.process_update(c, 'bot', callback(5, data['nonce']), sent + 300)
        assert c.execute('SELECT start FROM production_hours').fetchone()[0] == start


def test_midnight_confirmation_shows_previous_date(client):
    with db.connect() as c:
        now = yesterday_start() + 300
        start = yesterday_start() - 3600
        setup_bot(c, start)
        c.execute('INSERT OR IGNORE INTO production_workers(id,name,active,updated) VALUES (1,?,1,?)', ('Operator Mesin', now))
        selected = {'operator_id': 1, 'operator_name': c.execute('SELECT name FROM production_workers WHERE id=1').fetchone()[0], 'nonce': 'midnight'}
        c.execute('INSERT INTO telegram_sessions VALUES (?,?,?,?,?)', ('bot', '123', 'quick_kg', json.dumps(selected), now + 900))
        bot.process_update(c, 'bot', update(1, '100', now), now)
        body = reply(c)['text']
        assert f'{datetime.fromtimestamp(start, TZ):%Y-%m-%d} 23:00' in body
        assert f'{datetime.fromtimestamp(now, TZ):%Y-%m-%d} 00:00 WIB' in body
        assert session(c)[1]['start'] == start


def test_change_period_retains_zero_kg_and_invalidates_old_buttons(client):
    with db.connect() as c:
        now, start = setup_quick(c)
        bot.process_update(c, 'bot', update(1, '0', now), now)
        old = session(c)[1]['nonce']
        bot.process_update(c, 'bot', callback(2, old, 'period'), now + 1)
        assert session(c)[0] == 'date' and session(c)[1]['grams'] == 0
        assert set(session(c)[1]) == {'grams', 'nonce', 'operator_id', 'operator_name'} and session(c)[1]['nonce'] != old
        assert session(c)[1]['operator_id'] == 1
        assert '0 kg' in reply(c)['text']
        bot.process_update(c, 'bot', callback(3, old), now + 2)
        assert count(c) == 0 and session(c)[0] == 'date'
        bot.process_update(c, 'bot', update(4, 'hari ini', now), now + 3)
        bot.process_update(c, 'bot', update(5, '13', now), now + 4)
        _, new, expires = session(c)
        assert new['start'] == start - 3600 and new['grams'] == 0 and not new['automatic']
        assert new['nonce'] != old and expires == now + 904
        assert 'Periode dipilih manual' in reply(c)['text']
        # Neither Save nor Ubah periode on the previous message can affect the new draft.
        bot.process_update(c, 'bot', callback(6, old), now + 5)
        bot.process_update(c, 'bot', callback(7, old, 'period'), now + 6)
        assert session(c)[1] == new and session(c)[2] == expires
        bot.process_update(c, 'bot', callback(8, new['nonce']), now + 7)
        assert count(c) == 1 and c.execute('SELECT start FROM production_hours').fetchone()[0] == start - 3600


def test_duplicate_hour_offers_period_change_not_another_automatic_hour(client):
    with db.connect() as c:
        now, start = setup_quick(c)
        production.save_record(c, start, 1000, 'existing', 'web', now=now, operator_id=1)
        bot.process_update(c, 'bot', update(1, '500', now), now)
        data = session(c)[1]
        assert data['start'] == start
        assert 'sudah dilaporkan' in reply(c)['text']
        assert [b['text'] for row in reply(c)['reply_markup']['inline_keyboard'] for b in row] == ['Ubah periode', 'Batal', 'Menu']
        # Even a fabricated Save action with the known period nonce cannot overwrite.
        bot.process_update(c, 'bot', callback(2, data['nonce']), now + 1)
        assert c.execute('SELECT grams FROM production_hours').fetchone()[0] == 1000
        bot.process_update(c, 'bot', callback(3, data['nonce'], 'period'), now + 2)
        bot.process_update(c, 'bot', update(4, 'hari ini', now), now + 3)
        bot.process_update(c, 'bot', update(5, '14', now), now + 4)
        assert session(c)[0] == 'hour' and 'sudah dilaporkan' in reply(c)['text']
        bot.process_update(c, 'bot', update(6, '15', now), now + 5)
        assert session(c)[0] == 'hour' and 'sudah selesai' in reply(c)['text']
        bot.process_update(c, 'bot', update(7, '13', now), now + 6)
        assert session(c)[1]['grams'] == 500000


def test_pending_draft_not_silently_replaced_and_cancel_restarts(client):
    with db.connect() as c:
        now, start = setup_quick(c)
        bot.process_update(c, 'bot', update(1, '100', now), now)
        draft = session(c)
        for uid, text in enumerate(['200', '/produksi', '/bantuan'], 2):
            bot.process_update(c, 'bot', update(uid, text, now), now + uid)
            assert session(c) == draft
        bot.process_update(c, 'bot', update(5, '/batal', now), now + 5)
        assert session(c) is None
        bot.process_update(c, 'bot', callback(6, draft[1]['nonce']), now + 6)
        assert count(c) == 0
        bot.process_update(c, 'bot', update(7, '200', now), now + 7)
        assert session(c)[0] == 'quick_kg' and 'grams' not in session(c)[1]
        assert session(c)[1]['operator_id'] == 1
        bot.process_update(c, 'bot', update(9, '200', now), now + 9)
        assert session(c)[1]['grams'] == 200000 and session(c)[1]['start'] == start


@pytest.mark.parametrize('guard', ['unauthorized', 'revoked', 'group', 'owner', 'disabled', 'stale', 'missing_date', 'bad_date', 'nan_date', 'future_date'])
def test_quick_input_respects_access_and_message_timestamp_guards(client, guard):
    with db.connect() as c:
        now, _ = setup_quick(c, select=False)
        message = update(1, '500', now)
        if guard == 'unauthorized':
            message = update(1, '500', now, user='999')
        elif guard == 'revoked':
            c.execute('UPDATE production_operators SET active=0')
        elif guard == 'group':
            message['message']['chat']['type'] = 'group'
        elif guard == 'owner':
            c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
                      ('Owner', '123', 'bot', now, now))
        elif guard == 'disabled':
            c.execute('UPDATE production_config SET enabled=0')
        elif guard == 'stale':
            message['message']['date'] = now - 901
        elif guard == 'missing_date':
            del message['message']['date']
        elif guard == 'bad_date':
            message['message']['date'] = 'not-a-timestamp'
        elif guard == 'nan_date':
            message['message']['date'] = float('nan')
        elif guard == 'future_date':
            message['message']['date'] = now + 61
        bot.process_update(c, 'bot', message, now)
        assert session(c) is None and count(c) == 0


@pytest.mark.parametrize('guard', ['expired', 'revoked', 'wrong_nonce', 'other_user', 'changed_meter', 'duplicate'])
def test_quick_confirmation_rechecks_guards(client, guard):
    with db.connect() as c:
        now, start = setup_quick(c)
        bot.process_update(c, 'bot', update(1, '500', now), now)
        data = session(c)[1]
        cb = callback(2, data['nonce'])
        if guard == 'expired':
            now += 901
        elif guard == 'revoked':
            c.execute('UPDATE production_operators SET active=0')
        elif guard == 'wrong_nonce':
            cb = callback(2, 'wrong')
        elif guard == 'other_user':
            c.execute('INSERT INTO production_operators VALUES (?,?,1,?)', ('456', 'Other', now))
            cb = callback(2, data['nonce'], user=456)
        elif guard == 'changed_meter':
            collector.ingest(c, sample(start, 0) | {'id': 'meter2'})
            c.execute("UPDATE production_config SET device='meter2'")
        elif guard == 'duplicate':
            production.save_record(c, start, 1000, 'another operator', 'web', now=now, operator_id=1)
        bot.process_update(c, 'bot', cb, now)
        assert count(c) == (1 if guard == 'duplicate' else 0)
        assert count(c, 'production_audit') == (1 if guard == 'duplicate' else 0)
        if guard == 'duplicate':
            assert c.execute('SELECT grams FROM production_hours').fetchone()[0] == 1000


def test_selected_manual_draft_and_period_command_remain_usable(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        c.execute("UPDATE telegram_sessions SET stage='date'")
        for uid, text in enumerate(['hari ini', '12', '700'], 1):
            bot.process_update(c, 'bot', update(uid, text, now), now)
        data = session(c)[1]
        assert not data['automatic'] and data['grams'] == 700000
        bot.process_update(c, 'bot', update(4, '/periode', now), now)
        assert session(c)[1]['grams'] == 700000 and session(c)[0] == 'date'
        assert set(session(c)[1]) == {'grams', 'nonce', 'operator_id', 'operator_name'} and session(c)[1]['nonce'] != data['nonce']
        assert session(c)[1]['operator_id'] == 1
        bot.process_update(c, 'bot', update(5, 'kemarin', now), now)
        bot.process_update(c, 'bot', update(6, '23', now), now)
        assert session(c)[1]['grams'] == 700000


def test_quick_flow_through_polling_and_outbox_with_mocked_telegram(client):
    now = yesterday_start() + 15 * 3600 + 300
    start = now - 3900
    with db.connect() as c:
        setup_bot(c, start)
        c.execute('INSERT OR IGNORE INTO production_workers(id,name,active,updated) VALUES (1,?,1,?)', ('Operator Mesin', now))
        selected = {'operator_id': 1, 'operator_name': c.execute('SELECT name FROM production_workers WHERE id=1').fetchone()[0], 'nonce': 'poll-selected'}
        c.execute('INSERT INTO telegram_sessions VALUES (?,?,?,?,?)', ('12345', '123', 'quick_kg', json.dumps(selected), now + 900))
        settings = db.settings(c) | {'telegram_token_encrypted': security.cipher().encrypt(b'12345:fake-token').decode()}
        c.execute('UPDATE settings SET value=?', (json.dumps(settings),))
    calls, messages = [], []

    async def run():
        stop = asyncio.Event()
        polls = 0

        def handler(request):
            nonlocal polls
            method = request.url.path.rsplit('/', 1)[-1]
            calls.append(method)
            if method == 'getUpdates':
                polls += 1
                if polls == 1:
                    result = [update(1, '1000,5', now)]
                else:
                    with db.connect() as c:
                        row = c.execute('SELECT data FROM telegram_sessions').fetchone()
                        nonce = json.loads(row[0])['nonce']
                    result = [callback(2, nonce)]
                    stop.set()
                return httpx.Response(200, json={'ok': True, 'result': result})
            if method == 'sendMessage':
                messages.append(json.loads(request.content))
            return httpx.Response(200, json={'ok': True})

        original = bot.httpx.AsyncClient
        from unittest.mock import patch, AsyncMock
        with patch.object(bot.httpx, 'AsyncClient', side_effect=lambda **kw: original(transport=httpx.MockTransport(handler), **kw)), \
                patch.object(bot.time, 'time', return_value=now), patch.object(bot.asyncio, 'sleep', new_callable=AsyncMock):
            await bot.run(stop)

    asyncio.run(run())
    assert calls.count('getUpdates') == 2 and calls.count('sendMessage') == 2 and calls.count('answerCallbackQuery') == 1
    assert '14:00–15:00 WIB' in messages[0]['text'] and 'Tersimpan' in messages[1]['text']
    with db.connect() as c:
        record = c.execute('SELECT * FROM production_hours').fetchone()
        assert record['grams'] == 1000500 and record['start'] == start
        assert count(c, 'production_audit') == 1
        assert c.execute('SELECT offset FROM telegram_cursors').fetchone()[0] == 3
        assert c.execute('SELECT COUNT(*) FROM telegram_outbox WHERE sent IS NULL').fetchone()[0] == 0
