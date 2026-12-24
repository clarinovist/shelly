"""Receiver/outbox reliability: isolated SQLite and mocked Telegram transport only."""
import asyncio
import json
import logging
import sqlite3
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app import collector, db, security, telegram_chat_ui as ui, telegram_production as bot
from test_app import client, login
from test_owners import add, setup as setup_owners
from test_production import setup_bot, update, yesterday_start
from test_telegram_chat_ui import tap
from test_telegram_items import begin, setup as setup_items
from test_telegram_quick import count, reply, session, setup_quick

BOT = '12345'
TOKEN = '12345:fake-token'
DAY = 86400


def store_token(c):
    settings = db.settings(c) | {'telegram_token_encrypted': security.cipher().encrypt(TOKEN.encode()).decode()}
    c.execute('UPDATE settings SET value=?', (json.dumps(settings),))


def prepare_receiver():
    now = yesterday_start() + 15 * 3600 + 300
    with db.connect() as c:
        setup_bot(c, now - 3900)
        store_token(c)
    return now


def poll_once(now, updates):
    """Run the real receiver loop for exactly one getUpdates round."""
    requested = []

    async def run():
        stop = asyncio.Event()

        def handler(request):
            if request.url.path.endswith('/getUpdates'):
                requested.append(json.loads(request.content))
                stop.set()
                return httpx.Response(200, json={'ok': True, 'result': updates})
            return httpx.Response(200, json={'ok': True})

        original = bot.httpx.AsyncClient
        with patch.object(bot.httpx, 'AsyncClient',
                          side_effect=lambda **kw: original(transport=httpx.MockTransport(handler), **kw)), \
                patch.object(bot.time, 'time', return_value=now), \
                patch.object(bot.asyncio, 'sleep', new_callable=AsyncMock):
            await bot.run(stop)

    asyncio.run(run())
    return requested


def ok_response(request):
    return httpx.Response(200, json={'ok': True})


def drain(now, handler=ok_response):
    """One dispatch pass; returns (methods sent, sleep mock)."""
    methods = []

    def transport(request):
        methods.append(request.url.path.rsplit('/', 1)[-1])
        return handler(request)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
            with patch.object(bot.time, 'time', return_value=now), \
                    patch.object(bot.asyncio, 'sleep', new_callable=AsyncMock) as sleep:
                await bot.dispatch(http, TOKEN, BOT)
            return sleep

    sleep = asyncio.run(run())
    return methods, sleep


def queue_message(c, now, text='Balasan uji'):
    bot.enqueue(c, BOT, '123', text, now)


def queue_ack(c, now):
    payload = {'method': 'answerCallbackQuery', 'body': {'callback_query_id': 'cb'}, 'public': True}
    c.execute('INSERT INTO telegram_outbox(bot,user_id,payload,created,next_attempt) VALUES (?,?,?,?,?)',
              (BOT, '123', json.dumps(payload), now, now))


def outbox_row():
    with db.connect() as c:
        return dict(c.execute('SELECT * FROM telegram_outbox ORDER BY id DESC LIMIT 1').fetchone())


def failing(status=503, body=None):
    return lambda request: httpx.Response(status, json=body or {'ok': False})


def sent_texts(c):
    rows = c.execute('SELECT payload FROM telegram_outbox ORDER BY id')
    payloads = [json.loads(row[0]) for row in rows]
    return [p['body']['text'] for p in payloads if p['method'] == 'sendMessage']


# 1. One poisoned update must not stop the receiver.

def test_unexpected_error_skips_only_that_update(client, caplog):
    now = prepare_receiver()
    with patch.object(bot.item_ui, 'history_view', side_effect=TypeError('private detail')), \
            caplog.at_level(logging.WARNING, logger='shelly.production'):
        poll_once(now, [tap(1, 'hist:x'), update(2, '/id', now)])
    with db.connect() as c:
        assert [r[0] for r in c.execute('SELECT update_id FROM telegram_updates ORDER BY update_id')] == [1, 2]
        assert c.execute('SELECT offset FROM telegram_cursors').fetchone()[0] == 3
        # The failed update's callback ACK was rolled back; only /id got a reply.
        assert count(c, 'telegram_outbox') == 1 and '123' in sent_texts(c)[0]
        assert db.meta(c)['production_bot_error'] is None
    assert 'TypeError' in caplog.text and 'private detail' not in caplog.text


def test_transient_database_error_leaves_update_for_retry(client):
    now = prepare_receiver()
    with patch.object(bot.item_ui, 'history_view', side_effect=sqlite3.OperationalError('database is locked')):
        poll_once(now, [tap(1, 'hist:x'), update(2, '/id', now)])
    with db.connect() as c:
        assert count(c, 'telegram_updates') == 0 and count(c, 'telegram_cursors') == 0
        assert count(c, 'telegram_outbox') == 0
        assert db.meta(c)['production_bot_error']


def test_non_ascii_history_signature_is_a_stale_button(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        bot.process_update(c, 'bot', tap(1, 'hist:20260101:0:9:é'), now)
        assert reply(c)['text'] == ui.STALE_BUTTON


# 2. Failed replies are retried longer and reported.

def test_failed_message_gets_eight_attempts_with_exponential_backoff(client):
    now = prepare_receiver()
    with db.connect() as c:
        queue_message(c, now)
    delays, at = [], now
    for _ in range(12):
        methods, _sleep = drain(at, failing())
        if not methods:
            break
        delays.append(outbox_row()['next_attempt'] - at)
        at = outbox_row()['next_attempt']
    assert delays == [60 * 2 ** n for n in range(8)]
    assert outbox_row()['attempts'] == 8 and outbox_row()['sent'] is None


@pytest.mark.parametrize('retry_after,delay', [
    (600, 600), (10 ** 9, 3600), (5, 60), (-5, 60), (0, 60), ('600', 60), (True, 60), (None, 60)])
def test_429_retry_after_is_honoured_only_when_sane(client, retry_after, delay):
    now = prepare_receiver()
    with db.connect() as c:
        queue_message(c, now)
    drain(now, failing(429, {'ok': False, 'parameters': {'retry_after': retry_after}}))
    assert outbox_row()['next_attempt'] == now + delay


def test_callback_ack_is_tried_at_most_twice(client):
    now = prepare_receiver()
    with db.connect() as c:
        queue_ack(c, now)
    calls = [drain(now + step * 3600, failing())[0] for step in range(4)]
    assert [len(methods) for methods in calls] == [1, 1, 0, 0]
    # scripts/release_remote.py treats unsent rows below 5 attempts as pending work.
    assert outbox_row()['attempts'] == 5


def test_policy_blocked_message_is_never_sent_again(client):
    now = prepare_receiver()
    with db.connect() as c:
        queue_message(c, now)
        c.execute('UPDATE production_operators SET active=0')
    assert drain(now)[0] == []
    assert outbox_row()['attempts'] == 5
    with db.connect() as c:
        c.execute('UPDATE production_operators SET active=1')
    assert drain(now + 60)[0] == []
    assert outbox_row()['sent'] is None


def insert_outbox(c, created, *, attempts=8, error='Telegram menolak pesan atau jaringan bermasalah.',
                  method='sendMessage', sent=None):
    c.execute('INSERT INTO telegram_outbox(bot,user_id,payload,created,attempts,next_attempt,sent,error) '
              'VALUES (?,?,?,?,?,?,?,?)',
              (BOT, '123', json.dumps({'method': method, 'body': {}}), created, attempts, created, sent, error))


def test_admin_config_counts_only_recent_undelivered_messages(client):
    prepare_receiver()
    login(client)
    assert client.get('/shelly/api/production/config').json()['outbox_failed'] == 0
    with db.connect() as c:
        current = bot.time.time()
        insert_outbox(c, current - 60)
        insert_outbox(c, current - 6 * DAY)
        insert_outbox(c, current - 8 * DAY)
        insert_outbox(c, current - 60, attempts=5, error=bot.BLOCKED_ERROR)
        insert_outbox(c, current - 60, attempts=7)
        insert_outbox(c, current - 60, method='answerCallbackQuery')
        insert_outbox(c, current - 60, sent=current, error=None)
    assert client.get('/shelly/api/production/config').json()['outbox_failed'] == 2


# 3. Rate limit warns once and never drops an operator's save/cancel.

def flood(c, now, first, amount, message=None):
    for uid in range(first, first + amount):
        bot.process_update(c, 'bot', message(uid) if message else update(uid, '/menu', now), now)


def test_operator_gets_one_throttle_notice_then_silence(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        flood(c, now, 1, 45)
        texts = sent_texts(c)
        assert len(texts) == 31 and texts.count(bot.THROTTLE_NOTICE) == 1
        assert texts[-1] == bot.THROTTLE_NOTICE
        bot.process_update(c, 'bot', update(100, '/menu', now + 61), now + 61)
        assert len(sent_texts(c)) == 32


def test_callback_acks_do_not_consume_the_operator_limit(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        flood(c, now, 1, 30, lambda uid: tap(uid, 'nav:menu'))
        assert len(sent_texts(c)) == 30 and bot.THROTTLE_NOTICE not in sent_texts(c)


@pytest.mark.parametrize('finish,saved', [('confirm', 1), ('cancel_button', 0), ('cancel_command', 0)])
def test_operator_save_and_cancel_pass_the_normal_limit(client, finish, saved):
    with db.connect() as c:
        now, _ = setup_quick(c)
        bot.process_update(c, 'bot', update(1, '500', now), now)
        nonce = session(c)[1]['nonce']
        flood(c, now, 2, 40)
        final = {'confirm': tap(100, 'prod:' + nonce), 'cancel_button': tap(100, 'cancel:' + nonce),
                 'cancel_command': update(100, '/batal', now)}[finish]
        bot.process_update(c, 'bot', final, now)
        assert session(c) is None and count(c) == saved


def test_hard_cap_still_bounds_save_and_cancel(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        bot.process_update(c, 'bot', update(1, '500', now), now)
        nonce = session(c)[1]['nonce']
        flood(c, now, 2, 60, lambda uid: tap(uid, 'prod:wrong'))
        # 60 replies plus the single notice.
        assert len(sent_texts(c)) == 61 and sent_texts(c).count(bot.THROTTLE_NOTICE) == 1
        bot.process_update(c, 'bot', tap(100, 'prod:' + nonce), now)
        assert count(c) == 0 and len(sent_texts(c)) == 61


def test_unregistered_limit_stays_strict_and_silent(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        c.execute('DELETE FROM production_operators')
        flood(c, now, 1, 20, lambda uid: tap(uid, 'prod:forged'))
        assert len(sent_texts(c)) == 6 and bot.THROTTLE_NOTICE not in sent_texts(c)


# 4. Telegram may restart update IDs at a random value after a week of silence.

def seed_cursor(c, bot_id, now, age):
    c.execute('INSERT INTO telegram_cursors(bot,offset) VALUES (?,?)', (bot_id, 1000))
    if age is not None:
        c.execute('INSERT INTO telegram_updates(bot,update_id,created) VALUES (?,?,?)', (bot_id, 999, now - age))


@pytest.mark.parametrize('age,accepted', [(None, True), (7 * DAY, True), (5 * DAY, False), (0, False)])
def test_lower_update_id_is_accepted_only_after_a_long_silence(client, age, accepted):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_cursor(c, 'bot', now, age)
        bot.process_update(c, 'bot', update(5, '/menu', now), now)
        assert count(c, 'telegram_outbox') == int(accepted)
        assert c.execute('SELECT offset FROM telegram_cursors').fetchone()[0] == (6 if accepted else 1000)


def test_stale_cursor_still_dedupes_and_rejects_old_messages(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_cursor(c, 'bot', now, 7 * DAY)
        bot.process_update(c, 'bot', update(999, '/menu', now), now)
        assert count(c, 'telegram_outbox') == 0
        bot.process_update(c, 'bot', update(5, '500', now - 901), now)
        assert count(c, 'telegram_outbox') == 0 and count(c) == 0


@pytest.mark.parametrize('age,offset', [(7 * DAY, 0), (5 * DAY, 1000)])
def test_receiver_requests_offset_zero_when_cursor_is_stale(client, age, offset):
    now = prepare_receiver()
    with db.connect() as c:
        seed_cursor(c, BOT, now, age)
    assert poll_once(now, [])[0]['offset'] == offset


# 5. Accepted button transitions keep the draft alive.

def press(chat, action, advance):
    chat.tap(action, advance)
    return session(chat.c)


def test_accepted_callback_transition_extends_draft(client):
    with db.connect() as c:
        chat, items, _ = setup_items(c)
        begin(chat)
        nonce = session(c)[1]['nonce']
        stage, data, expires = press(chat, f'item:{nonce}:{items[0]["id"]}', 600)
        assert stage == 'item_kg' and expires == chat.now + 900
        stage, _, expires = press(chat, 'itback:' + data['nonce'], 600)
        assert stage == 'item_pick' and expires == chat.now + 900


@pytest.mark.parametrize('action', ['item:wrong:1', 'itnext:wrong', 'prod:wrong'])
def test_stale_callback_does_not_extend_draft(client, action):
    with db.connect() as c:
        chat, _, _ = setup_items(c)
        begin(chat)
        before = session(c)
        assert press(chat, action, 600) == before


def test_callbacks_never_extend_an_old_confirmation(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        bot.process_update(c, 'bot', update(1, '500', now), now)
        before = session(c)
        for uid, action in enumerate(['prod:wrong', 'nav:resume', 'itback:' + before[1]['nonce']], 2):
            bot.process_update(c, 'bot', tap(uid, action), now + 600)
            assert session(c) == before


# 6. Pacing only between consecutive chat messages.

@pytest.mark.parametrize('kinds,pauses', [
    (['message'], 0), (['ack', 'message'], 0), (['message', 'ack'], 0),
    (['message', 'message'], 1), (['message', 'ack', 'message', 'message'], 1)])
def test_dispatch_sleeps_only_between_consecutive_messages(client, kinds, pauses):
    now = prepare_receiver()
    with db.connect() as c:
        for kind in kinds:
            (queue_ack if kind == 'ack' else queue_message)(c, now)
    methods, sleep = drain(now)
    assert len(methods) == len(kinds) and sleep.await_count == pauses


# 7. An unreachable Telegram must not stall the meter polling loop.

def notify(handler):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with patch.object(collector.asyncio, 'sleep', new_callable=AsyncMock):
                await collector.dispatch_notifications(http)
    asyncio.run(run())


def test_notification_batch_stops_after_first_transport_error(client):
    with db.connect() as c:
        setup_owners(c)
        add(c, '123')
        add(c, '456')
        collector.condition(c, 'meter', 'power', True, 'Test', bot.time.time(), 0)
    sent = []

    def unreachable(request):
        sent.append(json.loads(request.content)['chat_id'])
        raise httpx.ConnectTimeout('mock', request=request)

    notify(unreachable)
    assert sent == ['123']
    with db.connect() as c:
        rows = c.execute('SELECT recipient,attempted,sent,error FROM alert_deliveries ORDER BY recipient').fetchall()
        assert rows[0]['attempted'] and rows[0]['error'] and rows[0]['sent'] is None
        assert rows[1]['attempted'] is None
        assert c.execute('SELECT delivery_error FROM alerts').fetchone()[0]
    notify(unreachable)
    assert sent == ['123', '456']


# 8. Out-of-range audit keys are a client error.

@pytest.mark.parametrize('start,status', [(2 ** 63, 422), (10 ** 30, 422), (-1, 422), (0, 200), (2 ** 63 - 1, 200)])
def test_audit_start_is_bounded(client, start, status):
    login(client)
    assert client.get(f'/shelly/api/production/audit?start={start}').status_code == status
