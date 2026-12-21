"""Operational-only Telegram display; isolated records and mocked sends, never live."""
import asyncio
import json
from datetime import datetime
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app import db, production, security, telegram_production as bot
from test_app import client, login
from test_production import update
from test_telegram_chat_ui import action_for, buttons, seed_stage, setup_quick, tap
from test_telegram_quick import count, reply, session

FORBIDDEN = ('kwh', 'biaya', 'rp/kg', 'rp_per_kg', 'kg/kwh', 'cakupan', 'tarif', 'listrik', 'produktivitas', 'konsumsi', 'energi tercatat', 'alokasi estimasi')


def visible(body):
    """Drop callback_data: its random token can contain a forbidden substring by chance."""
    if isinstance(body, dict):
        return {key: visible(value) for key, value in body.items() if key != 'callback_data'}
    if isinstance(body, list):
        return [visible(value) for value in body]
    return body


def assert_operational(body):
    text = json.dumps(visible(body), ensure_ascii=False).lower()
    assert not any(word in text for word in FORBIDDEN), text


def bodies(c):
    return [p['body'] for row in c.execute('SELECT payload FROM telegram_outbox')
            if (p := json.loads(row[0]))['method'] == 'sendMessage']


def test_screenshot_receipt_keeps_operational_fields_and_dashboard_analytics(client):
    with db.connect() as c:
        now, start = setup_quick(c)
        seed_stage(c, now, 'confirm')
        data = session(c)[1]
        assert_operational(reply(c))
        with patch.object(production, 'interval_energy', side_effect=AssertionError('Telegram renderer must not compute analytics')), \
                patch.object(production, 'metrics', side_effect=AssertionError('Telegram renderer must not compute ratios')):
            bot.process_update(c, 'bot', tap(10, action_for(c, 'Konfirmasi & simpan')), now)
        text = reply(c)['text']
        assert all(s in text for s in ('Tersimpan', '14:00–15:00 WIB', data['operator_name'], 'Pelapor:', '1000,5 kg'))
        assert_operational(reply(c))
        assert count(c) == count(c, 'production_audit') == 1
        report = production.report(c, datetime.fromtimestamp(start, bot.TZ).date().isoformat(), db.settings(c), now=now)
        row = next(r for r in report['rows'] if r['start'] == start)
        assert row['kwh'] == 80 and row['cost'] == 120000
        assert row['rp_per_kg'] == pytest.approx(120000 / 1000.5)
        assert row['kg_per_kwh'] == pytest.approx(1000.5 / 80)
    login(client)
    response = client.get('/shelly/api/production/report?day=' + report['day'])
    assert response.status_code == 200 and response.json()['rows'][14]['cost'] == 120000


@pytest.mark.parametrize('metric', ['energi tercatat', 'kwh', 'biaya listrik', 'rp/kg', 'kwh/kg', 'kg/kwh', 'produktivitas', 'cakupan energi', 'tarif', 'bukan biaya produksi total'])
def test_each_screenshot_metric_is_removed_from_both_automatic_and_late_receipts(client, metric):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, 'confirm')
        bot.process_update(c, 'bot', tap(10, action_for(c, 'Konfirmasi & simpan')), now)
        assert metric not in reply(c)['text'].lower()
        assert 'Tersimpan' in reply(c)['text']
        bot.process_update(c, 'bot', tap(11, 'nav:period'), now + 61)
        for uid, text in enumerate(['hari ini', '13', '100'], 13):
            bot.process_update(c, 'bot', update(uid, text, now + 61), now + 61)
        bot.process_update(c, 'bot', tap(16, action_for(c, 'Konfirmasi & simpan')), now + 61)
        assert metric not in reply(c)['text'].lower()
        assert 'Tersimpan' in reply(c)['text'] and count(c) == 2


@pytest.mark.parametrize('stage', ['quick_kg', 'date', 'hour', 'kg', 'confirm'])
@pytest.mark.parametrize('command', ['/start', '/bantuan', '/id', '/unknown', 'nav:menu', 'nav:help', 'nav:resume', 'prod:fake', 'bad:callback'])
def test_every_operator_navigation_stage_excludes_analytics(client, stage, command):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, stage)
        previous = session(c)
        message = update(10, command, now) if command.startswith('/') else tap(10, command)
        bot.process_update(c, 'bot', message, now + 1)
        assert_operational(reply(c))
        assert session(c) == previous
        assert count(c) == 0


def test_previous_period_entry_duplicate_and_errors_never_show_metrics(client):
    with db.connect() as c:
        now, start = setup_quick(c)
        seed_stage(c, now, 'confirm')
        bot.process_update(c, 'bot', tap(10, action_for(c, 'Ubah periode')), now)
        for uid, text in enumerate(['bad-date', 'hari ini', 'invalid-hour', '13'], 11):
            bot.process_update(c, 'bot', update(uid, text, now), now)
        assert session(c)[1]['start'] == start - 3600
        bot.process_update(c, 'bot', tap(15, action_for(c, 'Konfirmasi & simpan')), now)
        assert 'Tersimpan' in reply(c)['text'] and '13:00–14:00' in reply(c)['text']
        # The previous-period button starts late entry, it is not a new analytics report.
        bot.process_update(c, 'bot', tap(16, 'nav:period'), now + 61)
        for uid, text in enumerate(['hari ini', '13', '12', '-1', '0'], 18):
            bot.process_update(c, 'bot', update(uid, text, now + 61), now + 61)
        assert session(c)[1]['grams'] == 0
        for body in bodies(c):
            assert_operational(body)
        assert count(c) == 1


def enqueue_legacy(c, now, *, public=False, attempts=0):
    settings = db.settings(c) | {'telegram_token_encrypted': security.cipher().encrypt(b'12345:display-fixture').decode()}
    c.execute('UPDATE settings SET value=?', (json.dumps(settings),))
    body = {'chat_id': '123', 'text': 'Tersimpan\n100 kg\nEnergi tercatat: 42.927 kWh\nBiaya listrik: 47863 Rp\nRp/kg: 478.640\nKonsumsi: 0.429 kWh/kg\nProduktivitas: 2.330 kg/kWh\nCakupan energi: 100%. Tarif dan biaya listrik seluruh pabrik.',
            'reply_markup': {'inline_keyboard': [[{'text': 'Biaya/kg', 'callback_data': 'legacy'}]]}}
    c.execute('INSERT INTO telegram_outbox(bot,user_id,payload,created,next_attempt,attempts) VALUES (?,?,?,?,?,?)',
              ('12345','123',json.dumps({'method':'sendMessage','body':body,'public':public}),now,now,attempts))


def dispatch_capture(now, fail=False):
    sent = []

    async def run():
        def handler(request):
            sent.append((request.url.path.rsplit('/', 1)[-1], json.loads(request.content)))
            return httpx.Response(503 if fail else 200, json={'ok': not fail})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with patch.object(bot.time, 'time', return_value=now), patch.object(bot.asyncio, 'sleep', AsyncMock()):
                await bot.dispatch(http, '12345:display-fixture', '12345')
    asyncio.run(run())
    return sent


@pytest.mark.parametrize('public', [False, True])
@pytest.mark.parametrize('attempts', [0, 2])
def test_legacy_pending_or_retry_payload_replaced_not_stripped(client, public, attempts):
    with db.connect() as c:
        now, _ = setup_quick(c)
        enqueue_legacy(c, now, public=public, attempts=attempts)
    sent = dispatch_capture(now)
    assert len(sent) == 1
    assert_operational(sent[0][1])
    assert 'Pesan lama tidak ditampilkan' in sent[0][1]['text']
    assert 'Tersimpan' not in sent[0][1]['text'] and 'reply_markup' not in sent[0][1]
    with db.connect() as c:
        payload = json.loads(c.execute('SELECT payload FROM telegram_outbox ORDER BY id DESC LIMIT 1').fetchone()[0])
        assert payload['display_policy'] == 2 and payload['audience'] == 'operator'
        assert_operational(payload['body'])
        assert count(c) == 0


def test_legacy_failed_send_persists_safe_payload_for_retry(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        enqueue_legacy(c, now)
    assert_operational(dispatch_capture(now, fail=True)[0][1])
    assert_operational(dispatch_capture(now + 61)[0][1])


@pytest.mark.parametrize('change', ['revoked', 'owner_collision', 'owner_to_operator'])
def test_new_payload_cannot_cross_audience_after_role_change(client, change):
    with db.connect() as c:
        now, _ = setup_quick(c)
        config = db.settings(c) | {'telegram_token_encrypted': security.cipher().encrypt(b'12345:display-fixture').decode()}
        c.execute('UPDATE settings SET value=?', (json.dumps(config),))
        if change == 'owner_to_operator':
            c.execute('DELETE FROM production_operators')
            c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
                      ('Fixture owner','123','12345',now,now))
            bot.enqueue(c, '12345', '123', 'Owner-only status', now, public=True)
            c.execute('UPDATE telegram_owners SET active=0')
            c.execute('INSERT INTO production_operators VALUES (?,?,1,?)', ('123','Fixture reporter',now))
        else:
            bot.enqueue(c, '12345', '123', 'Produk jadi baik: 100 kg', now)
            if change == 'revoked':
                c.execute('UPDATE production_operators SET active=0')
            else:
                c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
                          ('Fixture owner','123','12345',now,now))
    assert dispatch_capture(now) == []
    with db.connect() as c:
        assert c.execute('SELECT attempts FROM telegram_outbox ORDER BY id DESC LIMIT 1').fetchone()[0] == 5
