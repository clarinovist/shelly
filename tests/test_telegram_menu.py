"""Menu/help tests use isolated SQLite and mocked Telegram, never real sends."""
import asyncio
import json
import re
import time
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app import db, security, telegram_menu as menu, telegram_production as bot
from test_app import client
from test_production import setup_bot, update, yesterday_start

TOKEN = '12345:fake-menu-secret'


def configure(c):
    setup_bot(c, yesterday_start())
    settings = db.settings(c) | {'telegram_token_encrypted': security.cipher().encrypt(TOKEN.encode()).decode()}
    c.execute('UPDATE settings SET value=?', (json.dumps(settings),))


def commands(jobs, key):
    return [item['command'] for name, method, body in jobs if name == key for item in body.get('commands', [])]


def test_registration_scopes_roles_and_revocation(client):
    with db.connect() as c:
        configure(c)
        c.execute('INSERT INTO production_operators VALUES (?,?,0,?)', ('456', 'Revoked', time.time()))
        jobs = menu.registrations(c, '12345')
        assert commands(jobs, 'private') == ['start', 'bantuan', 'id']
        assert commands(jobs, 'default') == commands(jobs, 'groups') == []
        assert commands(jobs, 'chat:123') == ['start', 'bantuan', 'id', 'produksi', 'periode', 'batal', 'laporan']
        assert commands(jobs, 'chat:456') == commands(jobs, 'private')
        c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
                  ('Owner', '123', '12345', time.time(), time.time()))
        assert commands(menu.registrations(c, '12345'), 'chat:123') == commands(jobs, 'private')
        c.execute('DELETE FROM telegram_owners')
        c.execute('UPDATE production_config SET enabled=0')
        assert commands(menu.registrations(c, '12345'), 'chat:123') == commands(jobs, 'private')
        for _, _, body in jobs:
            for cmd in body.get('commands', []):
                assert re.fullmatch('[a-z_]{1,32}', cmd['command'])
                assert 1 <= len(cmd['description']) <= 256


def test_sync_cached_retried_and_updates_revoked_scope(client, monkeypatch):
    with db.connect() as c:
        configure(c)
    calls, registered = [], {}
    fail = True

    def handle(request):
        body = json.loads(request.content)
        calls.append((request.url.path.rsplit('/', 1)[-1], body))
        failed = fail and body.get('scope', {}).get('type') == 'all_private_chats'
        return httpx.Response(500 if failed else 200, json={'ok': not failed})

    async def sync():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            await menu.sync_commands(http, TOKEN, registered)

    monkeypatch.setattr(menu.asyncio, 'sleep', AsyncMock())
    asyncio.run(sync())
    assert len(calls) == 5 and 'private' not in registered and 'chat:123' in registered
    with db.connect() as c:
        assert db.meta(c)['telegram_menu_error'] and TOKEN not in json.dumps(db.meta(c))
    fail = False
    asyncio.run(sync())
    assert len(calls) == 6 and 'private' in registered
    asyncio.run(sync())
    assert len(calls) == 6
    with db.connect() as c:
        c.execute('UPDATE production_operators SET active=0')
    asyncio.run(sync())
    assert len(calls) == 7
    assert calls[-1][1]['commands'] == menu.COMMON_COMMANDS
    with db.connect() as c:
        assert db.meta(c)['telegram_menu_error'] is None
        assert db.meta(c)['telegram_menu_success'] > 0
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM telegram_outbox').fetchone()[0] == 0


def test_sync_disabled_intake_still_has_common_menu_and_no_stale_token_calls(client, monkeypatch):
    with db.connect() as c:
        configure(c)
        c.execute('UPDATE production_config SET enabled=0')
    calls = []

    def handle(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={'ok': True})

    async def sync():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            await menu.sync_commands(http, TOKEN, {})
            await menu.sync_commands(http, '12345:wrong-secret', {})

    monkeypatch.setattr(menu.asyncio, 'sleep', AsyncMock())
    asyncio.run(sync())
    assert len(calls) == 5 and calls[-1]['commands'] == menu.COMMON_COMMANDS


@pytest.mark.parametrize('role', ['operator', 'owner', 'unregistered'])
@pytest.mark.parametrize('command', ['/', '/start', '/bantuan', '/id', '/tidakada'])
def test_help_for_each_role_without_access_grants(client, role, command):
    now = time.time()
    with db.connect() as c:
        configure(c)
        if role == 'owner':
            c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
                      ('Owner', '123', '12345', now, now))
        elif role == 'unregistered':
            c.execute('DELETE FROM production_operators')
        bot.process_update(c, '12345', update(1, command, now), now)
        row = c.execute('SELECT payload FROM telegram_outbox ORDER BY id DESC LIMIT 1').fetchone()
        assert row is not None
        payload = json.loads(row[0])
        text = payload['body']['text']
        assert '/bantuan' in text and 'Menu' in text
        assert '123' in text and len(text) < 4096
        buttons = [b for row in payload['body']['reply_markup']['inline_keyboard'] for b in row]
        assert any(b.get('callback_data') == 'nav:help' for b in buttons)
        if command == '/bantuan':
            assert all(cmd in text for cmd in ('/start', '/bantuan', '/id'))
        else:
            assert len(text) < 650  # Detailed instructions belong in help, not every welcome.
        if role == 'operator':
            assert 'akun pelapor produksi aktif' in text
            assert any(b.get('callback_data') == 'nav:input' for b in buttons)
            if command == '/bantuan':
                assert all(cmd in text for cmd in ('/produksi', '/periode', '/batal'))
                assert '15:05' in text and '14:00–15:00' in text
        else:
            assert '/produksi' not in text
            assert not any(b.get('callback_data') in ('nav:input', 'nav:period') for b in buttons)
            assert payload['public'] is True
            assert ('owner' if role == 'owner' else 'Belum') in text
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM telegram_sessions').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM production_operators WHERE active=1').fetchone()[0] == (role != 'unregistered')


def test_menu_loop_is_separate_from_intake_and_rotation_clears_cache(client, monkeypatch):
    with db.connect() as c:
        configure(c)
    snapshots = []

    async def scenario():
        stop = asyncio.Event()

        async def sync(http, token, registered, stop_event):
            snapshots.append((token, dict(registered)))
            registered['private'] = 'cached'
            if len(snapshots) == 1:
                with db.connect() as c:
                    settings = db.settings(c) | {'telegram_token_encrypted': security.cipher().encrypt(b'12345:rotated-secret').decode()}
                    c.execute('UPDATE settings SET value=?', (json.dumps(settings),))
            else:
                stop.set()

        async def timeout(awaitable, timeout):
            awaitable.close()
            raise asyncio.TimeoutError

        with patch.object(menu, 'sync_commands', side_effect=sync), patch.object(menu.asyncio, 'wait_for', side_effect=timeout):
            await menu.run(stop)

    asyncio.run(scenario())
    assert snapshots == [(TOKEN, {}), ('12345:rotated-secret', {})]


def test_menu_task_not_started_when_network_loops_disabled(client, monkeypatch):
    # client fixture starts the application with DISABLE_COLLECTOR=true.
    # A second isolated lifespan proves none of the network tasks is scheduled.
    from app.main import app, lifespan
    receiver = AsyncMock()
    menus = AsyncMock()
    monkeypatch.setattr(bot, 'run', receiver)
    monkeypatch.setattr(menu, 'run', menus)

    async def scenario():
        async with lifespan(app):
            pass

    asyncio.run(scenario())
    receiver.assert_not_awaited()
    menus.assert_not_awaited()


def test_help_preserves_pending_confirmation(client):
    now = time.time()
    with db.connect() as c:
        configure(c)
        selected = {'operator_id': 1, 'operator_name': 'Operator Mesin', 'nonce': 'selected-menu'}
        c.execute('INSERT INTO telegram_sessions VALUES (?,?,?,?,?)', ('12345', '123', 'quick_kg', json.dumps(selected), now + 900))
        bot.process_update(c, '12345', update(1, '1000', now), now)
        before = tuple(c.execute('SELECT * FROM telegram_sessions').fetchone())
        for uid, text in enumerate(['/', '/start', '/bantuan', '/id', '/unknown'], 2):
            bot.process_update(c, '12345', update(uid, text, now), now + uid)
            assert tuple(c.execute('SELECT * FROM telegram_sessions').fetchone()) == before
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0] == 0


def test_public_help_rate_limited_and_groups_ignored(client):
    now = time.time()
    with db.connect() as c:
        configure(c)
        for uid in range(1, 12):
            bot.process_update(c, '12345', update(uid, '/bantuan', now, user='999'), now)
        assert c.execute('SELECT COUNT(*) FROM telegram_outbox').fetchone()[0] == 6
        bot.process_update(c, '12345', update(12, '/bantuan', now, user='999', chat_type='group'), now)
        assert c.execute('SELECT COUNT(*) FROM telegram_outbox').fetchone()[0] == 6
