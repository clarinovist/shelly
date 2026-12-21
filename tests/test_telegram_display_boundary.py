"""Independent privacy-boundary review: isolated SQLite and mocked HTTP only."""
import asyncio
import json
from datetime import datetime
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app import collector, db, owners, production, security, telegram_production as bot
from app.energy import TZ
from test_app import client, login
from test_production import setup_bot, update, yesterday_start

BOT = '12345'
TOKEN = BOT + ':display-boundary-fixture'
FORBIDDEN = ('kwh', 'rp/kg', 'biaya', 'produktivitas', 'cakupan energi', 'tarif', 'energi tercatat', 'listrik seluruh pabrik')


def seed(c):
    now = yesterday_start() + 15 * 3600 + 300
    start = bot.previous_completed_hour(now)
    setup_bot(c, start)
    config = db.settings(c) | {'telegram_token_encrypted': security.cipher().encrypt(TOKEN.encode()).decode()}
    c.execute('UPDATE settings SET value=?', (json.dumps(config),))
    return now, start


def owner(c, now, user='456'):
    c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
              ('Fixture owner', user, BOT, now, now))


def callback(uid, action):
    return {'update_id': uid, 'callback_query': {'id': f'fixture-{uid}', 'from': {'id': 123}, 'data': action,
            'message': {'chat': {'type': 'private', 'id': 123}}}}


def payloads(c):
    return [json.loads(r[0]) for r in c.execute('SELECT payload FROM telegram_outbox ORDER BY id')]


def click(c, uid, label, now):
    body = next(p['body'] for p in reversed(payloads(c)) if p['method'] == 'sendMessage')
    action = next(b['callback_data'] for row in body['reply_markup']['inline_keyboard'] for b in row if b['text'] == label)
    bot.process_update(c, BOT, callback(uid, action), now)


def no_metrics(value):
    text = json.dumps(value, ensure_ascii=False).casefold()
    assert not any(word in text for word in FORBIDDEN), text


def drain(now, handler=None):
    requests = []
    def transport(request):
        method = request.url.path.rsplit('/', 1)[-1]
        assert method in ('sendMessage', 'answerCallbackQuery')
        requests.append((method, json.loads(request.content)))
        return handler(request) if handler else httpx.Response(200, json={'ok': True})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
            with patch.object(bot.time, 'time', return_value=now), patch.object(bot.asyncio, 'sleep', AsyncMock()):
                await bot.dispatch(http, TOKEN, BOT)
    asyncio.run(run())
    return requests


@pytest.mark.parametrize('queued', [False, True])
def test_legacy_alarm_target_must_not_deliver_financial_alerts_to_reporter(client, queued):
    with db.connect() as c:
        now, _ = seed(c)
        owner(c, now)
        config = db.settings(c) | {'telegram_enabled': True, 'telegram_chat_id': '123'}
        c.execute('UPDATE settings SET value=?', (json.dumps(config),))
        collector.condition(c, 'account', 'budget', True, 'Estimasi biaya energi melewati anggaran.', now - 10, 0)
        alert_id = c.execute('SELECT id FROM alerts').fetchone()[0]
        if queued:
            c.execute('INSERT INTO alert_batches VALUES (?)', (alert_id,))
            c.executemany('INSERT INTO alert_deliveries(alert_id,recipient) VALUES (?,?)', [(alert_id, '123'), (alert_id, '456')])
    sent = []
    async def run():
        def transport(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={'ok': True})
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
            with patch.object(collector.asyncio, 'sleep', AsyncMock()):
                await collector.dispatch_notifications(http)
    asyncio.run(run())
    assert [p['chat_id'] for p in sent] == ['456'], 'Only verified owner receives the financial alarm'
    with db.connect() as c:
        assert db.settings(c)['telegram_chat_id'] == '123', 'Display policy must not rewrite settings'
        assert c.execute('SELECT active FROM production_operators').fetchone()[0] == 1
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0] == 0


@pytest.mark.parametrize('target,managed,expected', [
    ('123', False, []), ('789', False, ['789']), ('-100987', False, ['-100987']),
    ('123', True, ['123']), ('456', True, ['456']),
])
def test_alarm_policy_preserves_verified_owner_and_nonreporter_targets(client, target, managed, expected):
    with db.connect() as c:
        now, _ = seed(c)
        if managed:
            owner(c, now, target)
        config = db.settings(c) | {'telegram_chat_id': target}
        assert owners.recipients(c, config) == expected


@pytest.mark.parametrize('public', [False, True])
@pytest.mark.parametrize('attempts', [0, 2])
def test_legacy_outbox_cannot_replay_metrics_or_metric_markup(client, public, attempts):
    with db.connect() as c:
        now, _ = seed(c)
        raw = {'method': 'sendMessage', 'public': public, 'body': {
            'chat_id': '123', 'text': 'Tersimpan\nProduk jadi baik: 100 kg\nBiaya listrik: 47863 Rp\nEnergi tercatat: 42 kWh',
            'reply_markup': {'inline_keyboard': [[{'text': 'Rp/kg: 478', 'callback_data': 'history:energy'}]]},
        }}
        c.execute('INSERT INTO telegram_outbox(bot,user_id,payload,created,attempts,next_attempt) VALUES (?,?,?,?,?,?)',
                  (BOT, '123', json.dumps(raw), now - 60, attempts, now - 1))
        session_before = [tuple(r) for r in c.execute('SELECT * FROM telegram_sessions')]
    sent = drain(now)
    for _, body in sent:
        no_metrics(body)
        assert 'Tersimpan' not in body.get('text', ''), 'Legacy notice must not invent save success'
    with db.connect() as c:
        assert [tuple(r) for r in c.execute('SELECT * FROM telegram_sessions')] == session_before
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM production_audit').fetchone()[0] == 0


def test_public_owner_message_queued_before_role_change_is_not_sent_to_reporter(client):
    with db.connect() as c:
        now, _ = seed(c)
        c.execute('UPDATE production_operators SET active=0')
        owner(c, now, '123')
        bot.process_update(c, BOT, update(1, '/bantuan', now), now)
        assert any('owner' in p['body'].get('text', '') for p in payloads(c))
        c.execute('UPDATE telegram_owners SET active=0')
        c.execute('UPDATE production_operators SET active=1')
    sent = drain(now)
    assert not any('owner / penerima' in p.get('text', '') for _, p in sent)
    for _, p in sent:
        no_metrics(p)


def test_callback_ack_never_replays_legacy_popup_metrics(client):
    with db.connect() as c:
        now, _ = seed(c)
        raw = {'method': 'answerCallbackQuery', 'public': True,
               'body': {'callback_query_id': 'old-callback', 'text': 'Biaya: Rp/kg 42', 'show_alert': True, 'url': 'https://example.invalid/finance'}}
        c.execute('INSERT INTO telegram_outbox(bot,user_id,payload,created,next_attempt) VALUES (?,?,?,?,?)',
                  (BOT, '123', json.dumps(raw), now, now))
    for method, body in drain(now):
        no_metrics(body)
        if method == 'answerCallbackQuery':
            assert set(body) == {'callback_query_id'}


def test_operator_receipt_does_not_even_read_energy_and_admin_analytics_still_work(client):
    with db.connect() as c:
        now, start = seed(c)
        original = {table: [tuple(r) for r in c.execute(f'SELECT * FROM {table}')] for table in ('samples', 'energy_intervals', 'settings')}
        bot.process_update(c, BOT, update(1, '/produksi', now), now)
        assert 'Operator: Budi' in payloads(c)[-1]['body']['text']
        assert 'worker:' not in json.dumps(payloads(c)[-1])
        bot.process_update(c, BOT, update(3, '1000', now), now)
        with patch.object(production, 'interval_energy', side_effect=AssertionError('Telegram must not read energy')):
            click(c, 4, 'Konfirmasi & simpan', now)
        for p in payloads(c):
            no_metrics(p['body'])
        receipt = next(p['body']['text'] for p in reversed(payloads(c)) if p['method'] == 'sendMessage')
        assert all(s in receipt for s in ('Tersimpan', 'Operator:', 'Pelapor:', '1000 kg', 'WIB'))
        assert c.execute('SELECT grams FROM production_hours').fetchone()[0] == 1000000
        for table, values in original.items():
            assert [tuple(r) for r in c.execute(f'SELECT * FROM {table}')] == values
    day = datetime.fromtimestamp(start, TZ).date().isoformat()
    assert client.get('/shelly/api/production/report?day=' + day).status_code == 401, 'Telegram access is not website access'
    login(client)
    report = client.get('/shelly/api/production/report?day=' + day).json()['rows'][14]
    assert report['kg'] == 1000 and report['kwh'] == 80 and report['cost'] == 120000
    assert report['rp_per_kg'] == 120 and report['kwh_per_kg'] == .08 and report['kg_per_kwh'] == 12.5
    assert report['complete'] is True
    exported = client.get('/shelly/api/production/export?day=' + day).text
    assert 'kWh_per_kg' in exported and 'biaya_listrik_Rp' in exported


@pytest.mark.parametrize('mutation', ['future_policy', 'boolean_policy', 'wrong_chat', 'unknown_method', 'malformed_json'])
def test_untrusted_envelope_variants_fail_closed(client, mutation):
    with db.connect() as c:
        now, _ = seed(c)
        bot.enqueue(c, BOT, '123', 'Produk jadi baik: 100 kg', now)
        job = c.execute('SELECT id,payload FROM telegram_outbox ORDER BY id DESC LIMIT 1').fetchone()
        p = json.loads(job['payload'])
        if mutation == 'future_policy':
            p['display_policy'] = 999
        elif mutation == 'boolean_policy':
            p['display_policy'] = True
        elif mutation == 'wrong_chat':
            p['body']['chat_id'] = '456'
        elif mutation == 'unknown_method':
            p['method'] = 'sendPhoto'
        else:
            p = None
        c.execute('UPDATE telegram_outbox SET payload=? WHERE id=?', ('broken{' if p is None else json.dumps(p), job['id']))
    assert drain(now) == []
    with db.connect() as c:
        assert c.execute('SELECT attempts FROM telegram_outbox').fetchone()[0] == 5


def test_retry_persists_safe_replacement_before_transport_then_rechecks_revocation(client):
    with db.connect() as c:
        now, _ = seed(c)
        raw = {'method': 'sendMessage', 'public': False,
               'body': {'chat_id': '123', 'text': 'Biaya listrik: 47863 Rp; 42 kWh'}}
        c.execute('INSERT INTO telegram_outbox(bot,user_id,payload,created,next_attempt) VALUES (?,?,?,?,?)',
                  (BOT, '123', json.dumps(raw), now, now))
    def failure(request):
        with db.connect() as c:
            stored = json.loads(c.execute('SELECT payload FROM telegram_outbox').fetchone()[0])
            no_metrics(stored['body'])
            assert stored['body'] == json.loads(request.content)
        return httpx.Response(503, json={'ok': False})
    assert len(drain(now, failure)) == 1
    with db.connect() as c:
        c.execute('UPDATE production_operators SET active=0')
    assert drain(now + 61) == []
    with db.connect() as c:
        assert c.execute('SELECT attempts FROM telegram_outbox').fetchone()[0] == 5


@pytest.mark.parametrize('action', ['/riwayat', '/ringkasan', '/rekap', '/tarif', 'history:energy', 'summary:cost'])
def test_unimplemented_history_or_analytics_requests_do_not_expose_metrics(client, action):
    with db.connect() as c:
        now, _ = seed(c)
        request = update(1, action, now) if action.startswith('/') else callback(1, action)
        bot.process_update(c, BOT, request, now)
        for p in payloads(c):
            no_metrics(p['body'])
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM telegram_sessions').fetchone()[0] == 0
