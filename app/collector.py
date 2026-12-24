import asyncio
import json
import logging
import os
import re
import sqlite3
import time
from datetime import datetime
from contextlib import closing

import httpx

from . import billing, db, owners
from .energy import TZ, normalize, split_interval
from .security import cipher

log = logging.getLogger('shelly.collector')
INTERVAL = 30
SERVER = os.environ.get('SHELLY_SERVER', 'https://shelly-284-eu.shelly.cloud').rstrip('/')


def ingest(c, sample):
    device, ts = sample['id'], sample['ts']
    previous = c.execute('SELECT ts,energy_wh FROM samples WHERE device=? ORDER BY ts DESC LIMIT 1', (device,)).fetchone()
    c.execute('''INSERT INTO devices VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                 model=excluded.model, online=excluded.online,
                 last_seen=MAX(devices.last_seen,excluded.last_seen),
                 payload=CASE WHEN excluded.last_seen>=devices.last_seen THEN excluded.payload ELSE devices.payload END''',
              (device, sample['model'], sample['online'], ts, json.dumps(sample)))
    if not sample['online'] or (previous and ts <= previous['ts']):
        return
    c.execute('INSERT OR IGNORE INTO samples VALUES (?,?,?,?,?)',
              (device, ts, sample['power'], sample['energy_wh'], json.dumps(sample)))
    if not previous:
        db.set_meta(c, f'first:{device}', ts)
        return
    delta = sample['energy_wh'] - previous['energy_wh']
    gap = ts - previous['ts']
    if gap > 300:
        # Do not count an unobserved interval as a sustained electrical condition.
        c.execute('DELETE FROM alert_state WHERE device=? AND alert_id IS NULL', (device,))
    if delta < 0:
        # Counter resets cannot be reconstructed. Do not count a false negative/huge positive.
        day = datetime.fromtimestamp(ts, TZ).date().isoformat()
        c.execute('INSERT INTO daily(device,day,resets) VALUES (?,?,1) ON CONFLICT(device,day) DO UPDATE SET resets=resets+1', (device, day))
        return
    c.execute('INSERT OR IGNORE INTO energy_intervals VALUES (?,?,?,?)',
              (device, previous['ts'], ts, delta / 1000))
    for day, kwh, seconds, estimated in split_interval(previous['ts'], ts, delta / 1000):
        c.execute('''INSERT INTO daily(device,day,kwh,seconds,estimated_seconds) VALUES (?,?,?,?,?)
                     ON CONFLICT(device,day) DO UPDATE SET kwh=kwh+excluded.kwh,
                     seconds=seconds+excluded.seconds, estimated_seconds=estimated_seconds+excluded.estimated_seconds''',
                  (device, day, kwh, seconds, estimated))


def condition(c, device, kind, active, message, now, delay):
    state = c.execute('SELECT * FROM alert_state WHERE device=? AND kind=?', (device, kind)).fetchone()
    if not active:
        if state:
            if state['alert_id']:
                c.execute('UPDATE alerts SET resolved=? WHERE id=? AND resolved IS NULL', (now, state['alert_id']))
            c.execute('DELETE FROM alert_state WHERE device=? AND kind=?', (device, kind))
        return
    if not state:
        c.execute('INSERT INTO alert_state VALUES (?,?,?,NULL)', (device, kind, now))
        state = {'since': now, 'alert_id': None}
    if state['alert_id'] is None and now - state['since'] >= delay:
        alert_id = c.execute('INSERT INTO alerts(device,kind,message,opened) VALUES (?,?,?,?)',
                             (device, kind, message, now)).lastrowid
        c.execute('UPDATE alert_state SET alert_id=? WHERE device=? AND kind=?', (alert_id, device, kind))


def evaluate_alerts(c, now, config):
    for row in c.execute('SELECT * FROM devices').fetchall():
        sample = json.loads(row['payload'])
        device = row['id']
        fresh = bool(row['online']) and now - row['last_seen'] <= config['offline_seconds']
        # Debounce explicit offline/missing status, which can flap for one poll.
        # Online-but-stale data already exceeded this window; do not wait twice.
        offline_delay = config['offline_seconds'] if not row['online'] else 0
        condition(c, device, 'offline', not fresh,
                  'Perangkat offline atau data meter tidak diperbarui melewati batas waktu.', now, offline_delay)
        phases = sample['phases']
        volts = [p['voltage'] for p in phases if p['voltage'] is not None]
        currents = [abs(p['current']) for p in phases if p['current'] is not None]
        avg = sum(currents) / len(currents) if currents else 0
        imbalance = max(abs(v - avg) for v in currents) / avg * 100 if avg >= 1 else 0
        checks = [
            ('power', config['power_limit_kw'] is not None and sample['power'] / 1000 > config['power_limit_kw'], 'Daya total melewati batas yang ditentukan.'),
            ('voltage', bool(volts) and ((config['voltage_min'] is not None and min(volts) < config['voltage_min']) or (config['voltage_max'] is not None and max(volts) > config['voltage_max'])), 'Tegangan salah satu fasa berada di luar batas.'),
            ('imbalance', config['imbalance_percent'] is not None and imbalance > config['imbalance_percent'], 'Ketidakseimbangan arus antar-fasa melewati batas.'),
            ('temperature', config['temperature_max'] is not None and sample['temperature'] is not None and sample['temperature'] > config['temperature_max'], 'Suhu internal perangkat melewati batas.'),
        ]
        for kind, active, message in checks:
            # Stale telemetry is unknown, not evidence that an electrical alarm recovered.
            if fresh:
                condition(c, device, kind, active, message, now, config['alert_delay_seconds'])
            else:
                c.execute('DELETE FROM alert_state WHERE device=? AND kind=? AND alert_id IS NULL', (device, kind))
    month = datetime.fromtimestamp(now, TZ).strftime('%Y-%m')
    month_cost, unpriced_days = billing.account_month_cost_detail(c, month, config)
    budget = config['monthly_budget']
    if budget is None:
        condition(c, 'account', 'budget', False, 'Estimasi biaya energi bulan ini melewati anggaran.', now, 0)
    elif month_cost is not None and (unpriced_days == 0 or month_cost > budget):
        # With unpriced days, a partial subtotal below budget is unknown, not an
        # all-clear; an already-over-budget subtotal is safe to alarm on.
        condition(c, 'account', 'budget', month_cost > budget, 'Estimasi biaya energi bulan ini melewati anggaran.', now, 0)


async def send_telegram(client, config, text):
    token = cipher().decrypt(config['telegram_token_encrypted'].encode()).decode()
    response = await client.post(f'https://api.telegram.org/bot{token}/sendMessage', json={
        'chat_id': config['telegram_chat_id'], 'text': text,
        'link_preview_options': {'is_disabled': True},
    })
    if response.status_code != 200 or not response.json().get('ok'):
        raise ValueError('Telegram menolak pesan. Periksa bot token dan chat ID.')


async def dispatch_notifications(client):
    config = db.settings()
    if not (config['telegram_enabled'] and config['telegram_token_encrypted']):
        return
    now = time.time()
    with db.connect() as c:
        targets = owners.recipients(c, config)
        if not targets:
            return
        # Snapshot destinations per alarm; new owners do not get old alarm history.
        fresh = c.execute('''SELECT id FROM alerts WHERE resolved IS NULL AND notified IS NULL
            AND NOT EXISTS (SELECT 1 FROM alert_batches WHERE alert_id=alerts.id) ORDER BY opened LIMIT 5''').fetchall()
        for row in fresh:
            c.execute('INSERT OR IGNORE INTO alert_batches VALUES (?)', (row['id'],))
            c.executemany('INSERT OR IGNORE INTO alert_deliveries(alert_id,recipient) VALUES (?,?)', [(row['id'], target) for target in targets])
        jobs = c.execute('''SELECT a.*,d.recipient FROM alert_deliveries d JOIN alerts a ON a.id=d.alert_id
            WHERE a.resolved IS NULL AND d.sent IS NULL AND (d.attempted IS NULL OR d.attempted<?)
            AND NOT EXISTS (SELECT 1 FROM alert_deliveries old JOIN alerts b ON b.id=old.alert_id
                WHERE old.recipient=d.recipient AND b.device=a.device AND b.kind=a.kind AND old.sent>?)
            ORDER BY a.opened,d.recipient LIMIT 10''', (now - 900, now - 3600)).fetchall()
    for row in jobs:
        with db.connect() as c:
            latest = db.settings(c)
            if not latest['telegram_enabled'] or not latest['telegram_token_encrypted']:
                return
            recently_sent = c.execute('''SELECT 1 FROM alert_deliveries d JOIN alerts a ON a.id=d.alert_id
                WHERE d.recipient=? AND a.device=? AND a.kind=? AND d.sent>? LIMIT 1''',
                (row['recipient'], row['device'], row['kind'], time.time() - 3600)).fetchone()
            if recently_sent:
                continue
            if row['recipient'] not in owners.recipients(c, latest):
                c.execute('UPDATE alert_deliveries SET attempted=?,error=? WHERE alert_id=? AND recipient=?',
                          (now, 'Penerima nonaktif atau tidak lagi terdaftar.', row['id'], row['recipient']))
                continue
        error, unreachable = None, False
        try:
            await send_telegram(client, latest | {'telegram_chat_id': row['recipient']}, f"Suryakita · Shelly\n{row['message']}\nWaktu: {datetime.fromtimestamp(row['opened'], TZ):%d %b %Y %H:%M} WIB\nhttps://suryakita.biz.id/shelly/")
        except Exception as exc:
            error = 'Pengiriman gagal. Periksa konfigurasi Telegram atau jaringan.'
            unreachable = isinstance(exc, httpx.TransportError)
        with db.connect() as c:
            c.execute('UPDATE alert_deliveries SET attempted=?,sent=?,error=? WHERE alert_id=? AND recipient=?',
                      (now, now if error is None else None, error, row['id'], row['recipient']))
            status = c.execute('SELECT MIN(sent) AS sent,SUM(sent IS NULL) AS pending FROM alert_deliveries WHERE alert_id=?', (row['id'],)).fetchone()
            c.execute('UPDATE alerts SET attempted=?,notified=?,delivery_error=? WHERE id=?',
                      (now, status['sent'], 'Sebagian penerima belum menerima pesan.' if status['pending'] else None, row['id']))
        if unreachable:
            break  # Each send can take the full timeout; do not stall meter polling.
        await asyncio.sleep(1.1)


def housekeeping(now):
    day = datetime.fromtimestamp(now, TZ).date().isoformat()
    with db.connect() as c:
        state = db.meta(c)
        c.execute('DELETE FROM sessions WHERE expires<?', (now,))
        if state.get('backup_day') == day:
            return
        c.execute('DELETE FROM samples WHERE ts<? AND ts<(SELECT MAX(s.ts) FROM samples s WHERE s.device=samples.device)', (now - 400 * 86400,))
        c.execute('DELETE FROM alerts WHERE opened<? AND resolved IS NOT NULL', (now - 400 * 86400,))
        c.execute('DELETE FROM thermo_samples WHERE ts<?', (now - 400 * 86400,))
    folder = db.DATA_DIR / 'backups'
    folder.mkdir(exist_ok=True)
    with db.connect() as source, closing(sqlite3.connect(folder / f'shelly-{day}.sqlite3')) as dest, dest:
        source.backup(dest)
    keep = folder / f'shelly-{day}.sqlite3'
    for path in folder.glob('shelly-*.sqlite3'):
        if path != keep:
            path.unlink()
    with db.connect() as c:
        db.set_meta(c, 'backup_day', day)


async def poll_once(client):
    if not re.fullmatch(r'https://shelly-[a-zA-Z0-9-]+\.shelly\.cloud', SERVER):
        raise RuntimeError('Invalid Shelly server hostname')
    key = os.environ.get('SHELLY_AUTH_KEY', '')
    if not key:
        raise RuntimeError('Shelly key is missing')
    response = await client.post(SERVER + '/device/all_status', data={
        'auth_key': key, 'show_info': 'true', 'no_shared': 'true',
    })
    response.raise_for_status()
    body = response.json()
    if body.get('isok') is not True:
        raise ValueError('Shelly rejected status request')
    statuses = body.get('data', {}).get('devices_status')
    if not isinstance(statuses, dict):
        raise ValueError('Invalid device status response')
    now = time.time()
    count = 0
    with db.connect() as c:
        c.execute('UPDATE devices SET online=0')
        for device, status in statuses.items():
            sample = normalize(device, status, now)
            if sample:
                ingest(c, sample)
                count += 1
        db.set_meta(c, 'last_success', now)
        db.set_meta(c, 'collector_error', None if count else 'Belum ada meter 3 fasa dengan data valid.')
        db.set_meta(c, 'last_attempt', now)


async def run(stop):
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        while not stop.is_set():
            try:
                await poll_once(client)
            except Exception as exc:
                # Do not log HTTP request URLs/bodies, which can contain credentials.
                log.warning('Cloud polling failed (%s)', type(exc).__name__)
                try:
                    with db.connect() as c:
                        db.set_meta(c, 'last_attempt', time.time())
                        db.set_meta(c, 'collector_error', 'Tidak dapat mengambil data Shelly Cloud. Akan dicoba kembali otomatis.')
                except Exception:
                    pass
            try:
                with db.connect() as c:
                    evaluate_alerts(c, time.time(), db.settings(c))
                await dispatch_notifications(client)
                housekeeping(time.time())
            except Exception as exc:
                log.error('Collector maintenance failed (%s)', type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=INTERVAL)
            except asyncio.TimeoutError:
                pass
