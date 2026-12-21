"""Synthetic clocks and mocked HTTP only; never call Shelly Cloud or Telegram."""
import asyncio
import json
import time

import httpx
import pytest

from test_app import client, sample, status
from app import collector, db, security


CONFIG = db.DEFAULT_SETTINGS | {'offline_seconds': 300}


def offline(c, ts, device='meter1'):
    collector.ingest(c, sample(ts) | {'id': device, 'online': False})


def alerts(c):
    return c.execute("SELECT * FROM alerts WHERE kind='offline' ORDER BY id").fetchall()


@pytest.mark.parametrize('delay', [180, 300, 600])
def test_offline_waits_full_configured_duration_and_survives_connections(client, delay):
    now = int(time.time())
    config = CONFIG | {'offline_seconds': delay}
    with db.connect() as c:
        collector.ingest(c, sample(now - 30))
        offline(c, now)
        collector.evaluate_alerts(c, now, config)
        assert not alerts(c)
        assert c.execute("SELECT since FROM alert_state WHERE kind='offline'").fetchone()[0] == now
    # Pending state is persisted, not an in-process timer. Updated offline payloads
    # must not restart the timer even when their source timestamps advance.
    with db.connect() as c:
        offline(c, now + delay - 1)
        collector.evaluate_alerts(c, now + delay - 1, config)
        assert not alerts(c)
        collector.evaluate_alerts(c, now + delay, config)
        collector.evaluate_alerts(c, now + delay + 30, config)
        assert len(alerts(c)) == 1
        assert alerts(c)[0]['opened'] == now + delay
        collector.ingest(c, sample(now + delay + 60, 1100))
        collector.evaluate_alerts(c, now + delay + 60, config)
        assert alerts(c)[0]['resolved'] == now + delay + 60


def test_short_offline_blips_cancel_and_restart_timer(client):
    now = int(time.time())
    with db.connect() as c:
        collector.ingest(c, sample(now - 30))
        for start in (now, now + 90):
            offline(c, start)
            collector.evaluate_alerts(c, start, CONFIG)
            assert not alerts(c)
            collector.ingest(c, sample(start + 33, 1100))
            collector.evaluate_alerts(c, start + 33, CONFIG)
            assert not alerts(c)
            assert c.execute("SELECT COUNT(*) FROM alert_state WHERE kind='offline'").fetchone()[0] == 0
        offline(c, now + 180)
        collector.evaluate_alerts(c, now + 180, CONFIG)
        collector.evaluate_alerts(c, now + 479, CONFIG)
        assert not alerts(c)  # 479 since first blip, but only 299 this episode
        collector.evaluate_alerts(c, now + 480, CONFIG)
        assert len(alerts(c)) == 1


def test_online_stale_data_does_not_wait_twice(client):
    now = int(time.time())
    with db.connect() as c:
        collector.ingest(c, sample(now))
        collector.evaluate_alerts(c, now + 300, CONFIG)
        assert not alerts(c)
        collector.evaluate_alerts(c, now + 301, CONFIG)
        assert alerts(c)[0]['opened'] == now + 301
        collector.evaluate_alerts(c, now + 630, CONFIG)
        assert len(alerts(c)) == 1
        # An online flag with an old timestamp is not evidence of recovery.
        collector.ingest(c, sample(now + 10, 1010))
        collector.evaluate_alerts(c, now + 640, CONFIG)
        assert alerts(c)[0]['resolved'] is None
        collector.ingest(c, sample(now + 650, 1100))
        collector.evaluate_alerts(c, now + 650, CONFIG)
        assert alerts(c)[0]['resolved'] == now + 650


def test_offline_grace_is_per_device_and_not_electrical_delay(client):
    now = int(time.time())
    config = CONFIG | {'power_limit_kw': 1, 'alert_delay_seconds': 60}
    with db.connect() as c:
        collector.ingest(c, sample(now))
        offline(c, now, 'meter2')
        collector.evaluate_alerts(c, now, config)
        collector.ingest(c, sample(now + 60, 1100))
        collector.evaluate_alerts(c, now + 60, config)
        assert not alerts(c)
        assert c.execute("SELECT COUNT(*) FROM alerts WHERE kind='power'").fetchone()[0] == 1
        offline(c, now + 90)
        collector.evaluate_alerts(c, now + 90, config)
        assert c.execute("SELECT resolved FROM alerts WHERE kind='power'").fetchone()[0] is None
        collector.evaluate_alerts(c, now + 300, config)
        assert [r['device'] for r in alerts(c)] == ['meter2']
        collector.evaluate_alerts(c, now + 390, config)
        assert [r['device'] for r in alerts(c)] == ['meter2', 'meter1']


def test_existing_open_alarm_stays_open_until_fresh_online_recovery(client):
    now = int(time.time())
    with db.connect() as c:
        offline(c, now)
        collector.condition(c, 'meter1', 'offline', True, 'Existing alarm', now - 60, 0)
        original_id = alerts(c)[0]['id']
        collector.evaluate_alerts(c, now, CONFIG)
        assert len(alerts(c)) == 1 and alerts(c)[0]['resolved'] is None
        collector.ingest(c, sample(now + 33))
        collector.evaluate_alerts(c, now + 33, CONFIG)
        assert alerts(c)[0]['id'] == original_id
        assert alerts(c)[0]['resolved'] == now + 33


def test_online_but_stale_status_is_not_recovery_from_offline(client):
    now = int(time.time())
    with db.connect() as c:
        offline(c, now - 600)
        collector.evaluate_alerts(c, now, CONFIG)
        assert not alerts(c)
        # Status returns online, but its data is still more than five minutes old.
        collector.ingest(c, sample(now - 590))
        collector.evaluate_alerts(c, now + 30, CONFIG)
        assert alerts(c)[0]['opened'] == now + 30
        offline(c, now + 60)
        collector.evaluate_alerts(c, now + 60, CONFIG)
        assert alerts(c)[0]['resolved'] is None


def test_failed_cloud_poll_preserves_last_status_and_uses_data_age(client, monkeypatch):
    now = int(time.time())
    monkeypatch.setenv('SHELLY_AUTH_KEY', 'mock-key')
    with db.connect() as c:
        collector.ingest(c, sample(now))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as http:
            with pytest.raises(httpx.HTTPStatusError):
                await collector.poll_once(http)
    asyncio.run(run())
    with db.connect() as c:
        assert c.execute('SELECT online FROM devices').fetchone()[0] == 1
        collector.evaluate_alerts(c, now + 299, CONFIG)
        assert not alerts(c)
        collector.evaluate_alerts(c, now + 301, CONFIG)
        assert alerts(c)[0]['opened'] == now + 301


@pytest.mark.parametrize('cloud_case', ['offline', 'missing', 'invalid'])
def test_cloud_blip_does_not_send_telegram_but_sustained_offline_sends_once(client, monkeypatch, cloud_case):
    now = int(time.time())
    clock = [now]
    healthy = [True]
    messages = []
    monkeypatch.setenv('SHELLY_AUTH_KEY', 'mock-key')
    monkeypatch.setattr(collector.time, 'time', lambda: clock[0])

    def handler(request):
        if request.url.host.endswith('.shelly.cloud'):
            payload = status(clock[0])
            if not healthy[0]:
                if cloud_case == 'offline':
                    payload['_dev_info']['online'] = False
                elif cloud_case == 'invalid':
                    del payload['_updated']
            statuses = {} if not healthy[0] and cloud_case == 'missing' else {'meter1': payload}
            return httpx.Response(200, json={'isok': True, 'data': {'devices_status': statuses}})
        assert request.url.host == 'api.telegram.org'
        messages.append(json.loads(request.content))
        return httpx.Response(200, json={'ok': True})

    async def run():
        with db.connect() as c:
            config = db.settings(c) | CONFIG | {
                'telegram_enabled': True, 'telegram_chat_id': '123',
                'telegram_token_encrypted': security.cipher().encrypt(b'123:fake').decode(),
            }
            c.execute('UPDATE settings SET value=? WHERE id=1', (json.dumps(config),))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            async def tick(offset, online):
                clock[0] = now + offset
                healthy[0] = online
                await collector.poll_once(http)
                with db.connect() as c:
                    collector.evaluate_alerts(c, clock[0], db.settings(c))
                await collector.dispatch_notifications(http)

            await tick(0, True)
            await tick(30, False)
            assert not messages
            await tick(63, True)
            await tick(90, False)
            await tick(389, False)
            assert not messages
            await tick(390, False)
            assert len(messages) == 1
            await tick(420, False)
            await tick(453, True)
            assert len(messages) == 1
            with db.connect() as c:
                assert len(alerts(c)) == 1
                assert alerts(c)[0]['opened'] == now + 390
                assert alerts(c)[0]['resolved'] == now + 453
                assert alerts(c)[0]['notified'] is not None

    asyncio.run(run())
