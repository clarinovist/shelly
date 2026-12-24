"""Chat buttons exercised through real handlers, isolated SQLite and mock HTTP only."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app import db, security, telegram_chat_ui as ui, telegram_production as bot
from test_app import client
from test_production import update
from test_telegram_quick import callback, count, reply, session, setup_quick as setup_selected


def setup_quick(c):
    return setup_selected(c, select=False)


def tap(uid, action, user=123):
    message = callback(uid, '', user=user)
    message['callback_query']['data'] = action
    return message


def buttons(c):
    return [b for row in reply(c)['reply_markup']['inline_keyboard'] for b in row]


def action_for(c, label):
    return next(b['callback_data'] for b in buttons(c) if b['text'] == label)


def seed_stage(c, now, stage):
    manual = stage in ('date', 'hour', 'kg')
    bot.process_update(c, 'bot', update(1, '/periode' if manual else '/produksi', now), now)
    texts = {'quick_kg': [], 'date': [], 'hour': ['hari ini'], 'kg': ['hari ini', '14'], 'confirm': ['1000,5']}[stage]
    for uid, text in enumerate(texts, 3):
        bot.process_update(c, 'bot', update(uid, text, now), now)
    assert session(c)[0] == stage


def test_buttons_follow_quick_flow_and_return_to_menu(client):
    with db.connect() as c:
        now, start = setup_quick(c)
        now += 54 * 60  # Select at 15:59; send kg shortly after the hour changes.
        bot.process_update(c, 'bot', update(1, '/start', now), now)
        assert [b['text'] for b in buttons(c)] == ['Input produksi', 'Input laporan terlambat', 'Laporan saya', 'Bantuan']
        bot.process_update(c, 'bot', tap(2, action_for(c, 'Input produksi')), now + 1)
        assert session(c)[1]['operator_id'] == 1 and 'Operator:' in reply(c)['text']
        assert session(c)[0] == 'quick_kg' and len(reply(c)['text']) < 400
        assert 'kg' in reply(c)['text'] and 'jam terakhir' in reply(c)['text']
        # Crossing an hour after tapping Input must still use the kg message time.
        sent = now + 6 * 60
        bot.process_update(c, 'bot', update(4, '1000,5', sent), sent + 2)
        assert session(c)[1]['start'] == start + 3600
        assert count(c) == 0
        save = tap(5, action_for(c, 'Konfirmasi & simpan'))
        bot.process_update(c, 'bot', save, sent + 3)
        assert 'Tersimpan' in reply(c)['text'] and session(c) is None
        assert any(b['text'] == 'Input produksi' for b in buttons(c))
        bot.process_update(c, 'bot', save, sent + 4)
        assert count(c) == count(c, 'production_audit') == 1


@pytest.mark.parametrize('stage', ['quick_kg', 'date', 'hour', 'kg', 'confirm'])
@pytest.mark.parametrize('action', ['nav:menu', 'nav:help', 'nav:id', 'nav:resume', 'nav:input', 'nav:period'])
def test_navigation_preserves_every_draft_stage_and_expiry(client, stage, action):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, stage)
        before = tuple(c.execute('SELECT * FROM telegram_sessions').fetchone())
        bot.process_update(c, 'bot', tap(10, action), now + 100)
        assert tuple(c.execute('SELECT * FROM telegram_sessions').fetchone()) == before
        assert count(c) == 0
        if action == 'nav:resume' and stage == 'confirm':
            assert '1000,5 kg' in reply(c)['text']
            assert action_for(c, 'Konfirmasi & simpan') == 'prod:' + session(c)[1]['nonce']
        elif action in ('nav:input', 'nav:period', 'nav:menu'):
            assert 'Masih ada draf' in reply(c)['text']
            assert 'nav:resume' in [b.get('callback_data') for b in buttons(c)]


@pytest.mark.parametrize('stage', ['quick_kg', 'date', 'hour', 'kg', 'confirm'])
def test_cancel_is_bound_to_draft_and_old_button_cannot_cancel_replacement(client, stage):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, stage)
        cancel = action_for(c, 'Batal')
        bot.process_update(c, 'bot', tap(10, cancel), now + 1)
        assert session(c) is None and 'dibatalkan' in reply(c)['text']
        assert count(c) == count(c, 'production_audit') == 0
        bot.process_update(c, 'bot', update(11, '250', now + 2), now + 2)
        current = session(c)
        bot.process_update(c, 'bot', tap(12, cancel), now + 3)
        assert session(c) == current and 'kedaluwarsa' in reply(c)['text']
        bot.process_update(c, 'bot', tap(13, cancel), now + 4)
        assert session(c) == current and count(c) == 0


def test_old_step_cancel_cannot_cancel_advanced_draft(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        bot.process_update(c, 'bot', tap(1, 'nav:period'), now)
        old_cancel = action_for(c, 'Batal')
        bot.process_update(c, 'bot', update(3, 'hari ini', now), now + 1)
        assert session(c)[0] == 'hour'
        current = session(c)
        bot.process_update(c, 'bot', tap(4, old_cancel), now + 2)
        assert session(c) == current
        bot.process_update(c, 'bot', tap(5, action_for(c, 'Batal')), now + 3)
        assert session(c) is None and count(c) == 0


def test_late_period_flow_and_zero_kg_resume(client):
    with db.connect() as c:
        now, start = setup_quick(c)
        bot.process_update(c, 'bot', tap(1, 'nav:period'), now)
        assert session(c)[0] == 'date' and session(c)[1]['operator_id'] == 1
        for uid, text in enumerate(['hari ini', '13', '0'], 3):
            bot.process_update(c, 'bot', update(uid, text, now), now + uid)
        assert session(c)[1]['start'] == start - 3600 and session(c)[1]['grams'] == 0
        old = session(c)
        bot.process_update(c, 'bot', tap(6, 'nav:menu'), now + 6)
        bot.process_update(c, 'bot', tap(7, action_for(c, 'Lanjutkan draf')), now + 7)
        assert session(c) == old and '0 kg' in reply(c)['text']
        bot.process_update(c, 'bot', tap(8, action_for(c, 'Ubah periode')), now + 8)
        assert session(c)[0] == 'date' and session(c)[1]['grams'] == 0
        bot.process_update(c, 'bot', tap(9, 'nav:resume'), now + 9)
        assert '0 kg' in reply(c)['text']


@pytest.mark.parametrize('role', ['owner', 'unregistered', 'revoked'])
@pytest.mark.parametrize('action', ['nav:menu', 'nav:input', 'nav:period', 'nav:help', 'nav:id', 'nav:resume', 'prod:fake', 'cancel:fake'])
def test_nonoperator_callbacks_never_offer_or_grant_production(client, role, action):
    with db.connect() as c:
        now, _ = setup_quick(c)
        if role == 'owner':
            c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
                      ('Owner', '123', 'bot', now, now))
        elif role == 'revoked':
            c.execute('UPDATE production_operators SET active=0')
        else:
            c.execute('DELETE FROM production_operators')
        bot.process_update(c, 'bot', tap(1, action), now)
        assert count(c) == 0 and session(c) is None
        assert all(b.get('callback_data') in (None, 'nav:help', 'nav:id') for b in buttons(c))
        assert any(b.get('url') == ui.DASHBOARD_URL for b in buttons(c)) == (role == 'owner')
        assert '/produksi' not in reply(c)['text']
        payloads = [json.loads(r[0]) for r in c.execute('SELECT payload FROM telegram_outbox')]
        assert len(payloads) == 2 and all(p['public'] for p in payloads)
        assert payloads[0]['method'] == 'answerCallbackQuery'
        if action == 'nav:id':
            assert c.execute('SELECT telegram_id FROM telegram_contacts').fetchone()[0] == '123'


@pytest.mark.parametrize('guard', ['expired', 'wrong_nonce', 'other_user', 'group', 'chat_mismatch', 'sender_bot', 'disabled'])
def test_cancel_guards(client, guard):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, 'confirm')
        original = session(c)
        cb = tap(10, action_for(c, 'Batal'))
        if guard == 'expired':
            now += 901
        elif guard == 'wrong_nonce':
            cb['callback_query']['data'] = 'cancel:wrong'
        elif guard == 'other_user':
            c.execute('INSERT INTO production_operators VALUES (?,?,1,?)', ('456', 'Other', now))
            cb = tap(10, cb['callback_query']['data'], user=456)
        elif guard == 'group':
            cb['callback_query']['message']['chat']['type'] = 'group'
        elif guard == 'chat_mismatch':
            cb['callback_query']['message']['chat']['id'] = 456
        elif guard == 'sender_bot':
            cb['callback_query']['from']['is_bot'] = True
        else:
            c.execute('UPDATE production_config SET enabled=0')
        bot.process_update(c, 'bot', cb, now)
        assert count(c) == 0
        if guard == 'expired':
            assert session(c) is None and 'kedaluwarsa' in reply(c)['text']
        else:
            assert session(c) == original


def test_expired_resume_does_not_resurrect_confirmation(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, 'confirm')
        before = tuple(c.execute('SELECT * FROM telegram_sessions').fetchone())
        bot.process_update(c, 'bot', tap(10, 'nav:resume'), now + 901)
        assert 'Input produksi' in [b['text'] for b in buttons(c)]
        assert not any(b.get('callback_data', '').startswith('prod:') for b in buttons(c))
        # Navigation is read-only. Physical expired-row cleanup remains the poller's job.
        assert tuple(c.execute('SELECT * FROM telegram_sessions').fetchone()) == before
        assert count(c) == 0


def test_legacy_draft_without_worker_requires_explicit_restart(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        c.execute('INSERT INTO telegram_sessions VALUES (?,?,?,?,?)', ('bot', '123', 'date', '{}', now + 900))
        before = session(c)
        bot.process_update(c, 'bot', tap(1, 'nav:resume'), now + 1)
        assert session(c) == before and '/batal' in reply(c)['text']
        bot.process_update(c, 'bot', update(2, 'hari ini', now), now + 2)
        assert session(c)[0] == 'date' and 'Identitas operator' in reply(c)['text']
        bot.process_update(c, 'bot', update(3, '/batal', now), now + 3)
        bot.process_update(c, 'bot', update(4, '/produksi', now), now + 4)
        assert session(c)[0] == 'quick_kg' and count(c) == 0


def test_public_callback_dispatch_ack_and_reply_use_mock_transport(client):
    token = '12345:test-chat-ui'
    with db.connect() as c:
        now, _ = setup_quick(c)
        c.execute('DELETE FROM production_operators')
        config = db.settings(c) | {'telegram_token_encrypted': security.cipher().encrypt(token.encode()).decode()}
        c.execute('UPDATE settings SET value=?', (json.dumps(config),))
        bot.process_update(c, '12345', tap(1, 'nav:id'), now)
    sent = []

    def handle(request):
        sent.append((request.url.path.rsplit('/', 1)[-1], json.loads(request.content)))
        return httpx.Response(200, json={'ok': True})

    async def dispatch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            with patch.object(bot.time, 'time', return_value=now), patch.object(bot.asyncio, 'sleep', AsyncMock()):
                await bot.dispatch(http, token, '12345')
                await bot.dispatch(http, token, '12345')

    asyncio.run(dispatch())
    assert [method for method, _ in sent] == ['answerCallbackQuery', 'sendMessage']
    assert sent[0][1]['callback_query_id'] == 'cb1' and '123' in sent[1][1]['text']


@pytest.mark.parametrize('role,maximum', [('unregistered', 6), ('operator', 30)])
def test_callback_flood_is_bounded_and_deduplicated(client, role, maximum):
    with db.connect() as c:
        now, _ = setup_quick(c)
        if role == 'unregistered':
            c.execute('DELETE FROM production_operators')
        for uid in range(1, 50):
            cb = tap(uid, 'nav:menu')
            bot.process_update(c, 'bot', cb, now)
            bot.process_update(c, 'bot', cb, now)
        sent = c.execute("SELECT COUNT(*) FROM telegram_outbox WHERE json_extract(payload,'$.method')='sendMessage'").fetchone()[0]
        assert sent == maximum + (role == 'operator')  # Operators also get one throttle notice.
        assert count(c, 'telegram_outbox') == sent + maximum  # One ACK per answered tap.
        assert count(c) == 0


def test_revocation_clears_draft_even_when_public_rate_limit_is_exhausted(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, 'confirm')
        for uid in range(10, 13):
            bot.process_update(c, 'bot', tap(uid, 'nav:menu'), now)
        assert count(c, 'telegram_outbox') >= 6
        c.execute('UPDATE production_operators SET active=0')
        bot.process_update(c, 'bot', tap(20, 'nav:menu'), now)
        assert session(c) is None  # Revocation cleanup must precede reply throttling.
        assert count(c) == 0


@pytest.mark.parametrize('stage', ['quick_kg', 'date', 'hour', 'kg', 'confirm'])
def test_text_navigation_does_not_renew_any_stage(client, stage):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, stage)
        before = session(c)
        for uid, text in enumerate(['/', '/start', '/bantuan', '/id', '/menu', '/typo'], 10):
            bot.process_update(c, 'bot', update(uid, text, now + 100), now + 100)
            assert session(c) == before
        assert count(c) == 0


def test_expired_navigation_cannot_extend_save_window(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, 'confirm')
        nonce = session(c)[1]['nonce']
        bot.process_update(c, 'bot', tap(10, 'nav:resume'), now + 899)
        assert action_for(c, 'Konfirmasi & simpan') == 'prod:' + nonce
        bot.process_update(c, 'bot', tap(11, 'prod:' + nonce), now + 901)
        assert count(c) == 0 and session(c) is None


def test_every_keyboard_is_valid_small_and_points_to_implemented_actions():
    for role in ('operator', 'owner', 'unregistered'):
        for stage in ('', 'date', 'confirm'):
            markup = ui.menu_keyboard(role, stage, {'nonce': 'a' * 16})
            rows = markup['inline_keyboard']
            assert 1 <= len(rows) <= 3
            for row in rows:
                assert 1 <= len(row) <= 2
                for b in row:
                    assert b['text'] and (('url' in b) != ('callback_data' in b))
                    if 'callback_data' in b:
                        action = b['callback_data']
                        assert len(action.encode()) <= 64
                        assert action in ('nav:input', 'nav:period', 'nav:reports', 'nav:help', 'nav:id', 'nav:resume') or action.startswith('cancel:')
