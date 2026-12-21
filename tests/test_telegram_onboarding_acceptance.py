"""Onboarding acceptance: disposable SQLite/API + mock Telegram, never live access."""
import asyncio
import json
import time
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app import collector, db, security, telegram_menu as menu, telegram_production as bot
from test_app import client, login, sample
from test_production import update

BOT = '12345'
TOKEN = BOT + ':onboarding-test-only'


def prepare(c, now):
    """Only a meter and intake configuration; no inferred worker or reporter."""
    start = bot.previous_completed_hour(now)
    collector.ingest(c, sample(start, 0))
    collector.ingest(c, sample(start + 3600, 80000))
    config = db.settings(c) | {
        'telegram_token_encrypted': security.cipher().encrypt(TOKEN.encode()).decode(),
        'tariff': 1500,
    }
    c.execute('UPDATE settings SET value=?', (json.dumps(config),))
    c.execute('UPDATE production_config SET enabled=1')
    return start


def tap(uid, action, user=123):
    return {'update_id': uid, 'callback_query': {
        'id': f'acceptance-{uid}', 'from': {'id': user}, 'data': action,
        'message': {'chat': {'type': 'private', 'id': user}},
    }}


def latest(c):
    payloads = [json.loads(r[0]) for r in c.execute('SELECT payload FROM telegram_outbox ORDER BY id DESC')]
    return next(p['body'] for p in payloads if p['method'] == 'sendMessage')


def buttons(body):
    return [b for row in body['reply_markup']['inline_keyboard'] for b in row]


def action(c, label):
    return next(b['callback_data'] for b in buttons(latest(c)) if b['text'] == label)


def session(c):
    row = c.execute('SELECT * FROM telegram_sessions WHERE bot=? AND user_id=?', (BOT, '123')).fetchone()
    return (row['stage'], json.loads(row['data']), row['expires']) if row else None


def table(c, name):
    # Only test-owned table constants are passed here, never user input.
    return [dict(r) for r in c.execute('SELECT * FROM ' + name)]


def chat_commands(c):
    registrations = menu.registrations(c, BOT)
    body = next((body for key, _, body in registrations if key == 'chat:123'), None)
    if body is None:
        body = next(body for key, _, body in registrations if key == 'private')
    return [cmd['command'] for cmd in body['commands']]


@pytest.mark.parametrize('role', ['owner', 'unregistered', 'revoked', 'reporter', 'owner_reporter_collision'])
@pytest.mark.parametrize('has_worker', [False, True])
def test_fresh_menu_matches_authorization_not_worker_master(client, role, has_worker):
    now = time.time()
    with db.connect() as c:
        prepare(c, now)
        if has_worker:
            c.execute('INSERT INTO production_workers(name,active,updated) VALUES (?,1,?)', ('Fixture worker', now))
        if role in ('reporter', 'revoked', 'owner_reporter_collision'):
            c.execute('INSERT INTO production_operators VALUES (?,?,?,?)', ('123', 'Fixture reporter', role != 'revoked', now))
        if role in ('owner', 'owner_reporter_collision'):
            c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
                      ('Fixture owner', '123', BOT, now, now))
        before = {name: table(c, name) for name in ('production_workers', 'production_operators', 'telegram_owners', 'settings')}
        bot.process_update(c, BOT, update(1, '/start', now), now)
        message = latest(c)
        offered = [b.get('callback_data') for b in buttons(message)]
        assert ('nav:input' in offered) == (role == 'reporter')
        assert ('produksi' in chat_commands(c)) == (role == 'reporter')
        assert any(b.get('text') == 'Buka dashboard' for b in buttons(message)) == (role in ('owner', 'owner_reporter_collision'))
        assert '123' in message['text'] and 'nav:help' in offered
        assert not table(c, 'production_hours') and session(c) is None
        for name, rows in before.items():
            assert table(c, name) == rows
        if role == 'reporter':
            bot.process_update(c, BOT, tap(2, action(c, 'Input produksi')), now + 1)
            assert session(c) is None  # Worker existence does not establish an identity link.
            assert not any(b.get('callback_data', '').startswith('worker:') for b in buttons(latest(c)))
            assert all(word in latest(c)['text'] for word in ('belum terhubung', 'admin', 'website', '/batal'))
            assert not table(c, 'production_hours')


def test_local_api_setup_then_fresh_start_supports_entire_report_without_real_telegram(client):
    now = time.time()
    with db.connect() as c:
        start = prepare(c, now)
        bot.process_update(c, BOT, update(1, '/start', now), now)
        assert all(b.get('callback_data') != 'nav:input' for b in buttons(latest(c)))
        assert table(c, 'telegram_contacts')[0]['telegram_id'] == '123'
        assert not table(c, 'production_workers') and not table(c, 'production_operators')
    headers = login(client)
    created = client.put('/shelly/api/production/workers', json={'name': 'Fixture machine worker'}, headers=headers)
    assert created.status_code == 200
    worker = created.json()
    with db.connect() as c:
        # Registering a physical worker alone must not grant the sender access.
        bot.process_update(c, BOT, update(2, '/start', now), now)
        assert all(b.get('callback_data') != 'nav:input' for b in buttons(latest(c)))
        assert not table(c, 'production_operators')
    registered = client.put('/shelly/api/production/reporters', json={
        'telegram_id': '123', 'name': 'Fixture shift reporter', 'active': True, 'operator_id': worker['id'],
    }, headers=headers)
    assert registered.status_code == 200
    with db.connect() as c:
        bot.process_update(c, BOT, update(3, '/start', now), now)
        assert 'akun pelapor produksi aktif' in latest(c)['text']
        assert 'produksi' in chat_commands(c)
        bot.process_update(c, BOT, tap(4, action(c, 'Input produksi')), now)
        assert not any(b.get('callback_data', '').startswith('worker:') for b in buttons(latest(c)))
        assert session(c)[0] == 'quick_kg' and session(c)[1]['operator_id'] == worker['id']
        assert 'kg' in latest(c)['text'] and not table(c, 'production_hours')
        bot.process_update(c, BOT, update(6, '1000,5', now), now)
        stage, data, expiry = session(c)
        assert stage == 'confirm' and data['start'] == start and data['grams'] == 1000500
        summary = latest(c)['text']
        assert all(text in summary for text in ('Fixture machine worker', 'Fixture shift reporter', '1000,5 kg', 'WIB'))
        assert not table(c, 'production_hours') and not table(c, 'production_audit')
        save_action = action(c, 'Konfirmasi & simpan')
        cb = tap(7, save_action)
        bot.process_update(c, BOT, cb, now + 1)
        bot.process_update(c, BOT, cb, now + 2)
        bot.process_update(c, BOT, tap(8, save_action), now + 3)
        rows = table(c, 'production_hours')
        assert len(rows) == len(table(c, 'production_audit')) == 1
        assert rows[0]['operator_name'] == 'Fixture machine worker'
        assert rows[0]['reported_by'] == 'telegram:123 (Fixture shift reporter)'
        assert rows[0]['grams'] == 1000500 and rows[0]['start'] == start
        assert session(c) is None
    calls = []

    def transport(request):
        method = request.url.path.rsplit('/', 1)[-1]
        assert method in ('sendMessage', 'answerCallbackQuery')  # Never even mock an extra intake consumer.
        calls.append(method)
        return httpx.Response(200, json={'ok': True})

    async def drain():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
            with patch.object(bot.time, 'time', return_value=now + 10), patch.object(bot.asyncio, 'sleep', AsyncMock()):
                for _ in range(3):
                    await bot.dispatch(http, TOKEN, BOT)

    asyncio.run(drain())
    assert 'sendMessage' in calls and 'answerCallbackQuery' in calls
    with db.connect() as c:
        # Two queued pre-approval menus belong to the old unregistered audience.
        # Do not send stale-role messages after the account becomes a reporter.
        blocked = c.execute('SELECT payload,attempts FROM telegram_outbox WHERE sent IS NULL').fetchall()
        assert len(blocked) == 2
        assert all(row['attempts'] == 5 and json.loads(row['payload'])['audience'] == 'unregistered' for row in blocked)
        assert len(table(c, 'production_hours')) == 1


@pytest.mark.parametrize('role', ['owner', 'unregistered', 'revoked'])
@pytest.mark.parametrize('command', ['/produksi', 'nav:input', 'worker:forged:1', 'prod:forged'])
def test_unauthorized_direct_commands_and_forged_callbacks_cannot_grant_input(client, role, command):
    now = time.time()
    with db.connect() as c:
        prepare(c, now)
        c.execute('INSERT INTO production_workers(name,active,updated) VALUES (?,1,?)', ('Fixture worker', now))
        if role == 'owner':
            c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
                      ('Fixture owner', '123', BOT, now, now))
        elif role == 'revoked':
            c.execute('INSERT INTO production_operators VALUES (?,?,0,?)', ('123', 'Fixture revoked', now))
        request = update(1, command, now) if command.startswith('/') else tap(1, command)
        bot.process_update(c, BOT, request, now)
        assert session(c) is None and not table(c, 'production_hours') and not table(c, 'production_audit')
        assert not any(b.get('callback_data', '').startswith(('nav:input', 'worker:', 'prod:')) for b in buttons(latest(c)))
        assert c.execute('SELECT COUNT(*) FROM production_operators WHERE active=1').fetchone()[0] == 0


def test_owner_cannot_be_silently_promoted_via_reporter_registration(client):
    now = time.time()
    with db.connect() as c:
        prepare(c, now)
        c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
                  ('Fixture owner', '123', BOT, now, now))
    headers = login(client)
    response = client.put('/shelly/api/production/reporters', json={'telegram_id': '123', 'name': 'Fixture owner'}, headers=headers)
    assert response.status_code == 400 and 'owner' in response.json()['detail']
    with db.connect() as c:
        assert not table(c, 'production_operators') and not table(c, 'production_workers')
        bot.process_update(c, BOT, update(1, '/start', now), now)
        assert any(b.get('text') == 'Buka dashboard' for b in buttons(latest(c)))
        assert 'produksi' not in chat_commands(c)


@pytest.mark.parametrize('role', ['owner', 'unregistered', 'reporter'])
@pytest.mark.parametrize('command', ['/start', '/bantuan'])
def test_onboarding_explains_role_and_exact_admin_setup_location(client, role, command):
    now = time.time()
    with db.connect() as c:
        prepare(c, now)
        if role == 'owner':
            c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
                      ('Fixture owner', '123', BOT, now, now))
        elif role == 'reporter':
            c.execute('INSERT INTO production_operators VALUES (?,?,1,?)', ('123', 'Fixture reporter', now))
        bot.process_update(c, BOT, update(1, command, now), now)
        text = latest(c)['text']
        if role == 'reporter':
            assert 'Produksi → Daftar operator produksi' in text
            assert 'pelapor' in text and 'Input produksi' in text
        else:
            assert 'Produksi → Telegram & akses pelapor → Akun Telegram pelapor' in text
            assert 'pelapor' in text
            if role == 'owner':
                assert 'akun pelapor terpisah' in text
                assert 'bukan owner' in text
                assert 'perlu login website' in text
            else:
                assert '/start' in text and 'admin' in text
                assert 'Nama operator saja tidak memberi izin Telegram' in text
        if command == '/start':
            assert len(text) < 650
        assert session(c) is None and not table(c, 'production_hours')


def test_missing_worker_message_names_admin_location_and_reload_steps(client):
    now = time.time()
    with db.connect() as c:
        prepare(c, now)
        c.execute('INSERT INTO production_operators VALUES (?,?,1,?)', ('123', 'Fixture reporter', now))
        bot.process_update(c, BOT, update(1, '/produksi', now), now)
        text = latest(c)['text']
        assert 'Produksi → Daftar operator produksi' in text
        assert 'admin' in text and '/batal' in text and 'Input produksi' in text
        assert 'website' in text
        assert session(c) is None and 'belum terhubung' in text
        assert not table(c, 'production_hours')


def test_disabled_intake_does_not_advertise_production_or_consume_update(client):
    now = time.time()
    with db.connect() as c:
        prepare(c, now)
        c.execute('INSERT INTO production_operators VALUES (?,?,1,?)', ('123', 'Fixture reporter', now))
        c.execute('UPDATE production_config SET enabled=0')
        assert 'produksi' not in chat_commands(c)
        bot.process_update(c, BOT, update(1, '/start', now), now)
        assert not table(c, 'telegram_outbox') and not table(c, 'telegram_updates')
        assert not table(c, 'production_hours')
