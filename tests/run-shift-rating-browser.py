"""Shift rating UI on disposable SQLite; ratings/settings responses follow the API contract.

Requires headless Chrome CDP on 9223 and puppeteer-core.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from urllib.request import urlopen

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

with socket.socket() as probe:
    probe.bind(('127.0.0.1', 0))
    PORT = probe.getsockname()[1]
URL = f'http://localhost:{PORT}'

def seed_shifts(c, date, start):
    """Two finished shifts for the unmocked pass: a two-hour stop in shift 1, a poor ratio in shift 2."""
    from app import production_shifts
    c.execute('INSERT INTO production_workers(id,name,active,updated) VALUES (1,?,1,?)', ('Budi', time.time()))
    schedule = production_shifts.create_schedule(c, date, '07:00', 2, 'admin', 0, start - 86400)
    for offset in range(0, 86400, 30):
        watts = 5000 if 3600 <= offset < 10800 else 40000
        c.execute('INSERT OR IGNORE INTO samples VALUES (?,?,?,?,?)', ('meter1', start + offset, watts, 0, '{}'))
    c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)', ('meter1', start, start + 86400, 960))
    for number, grams in ((1, 1_000_000), (2, 600_000)):
        period = production_shifts.resolve(c, date, number, schedule['id'])
        production_shifts.save(c, period, grams, 'test', 'web', operator_id=1)


with tempfile.TemporaryDirectory(prefix='shelly-rating-browser-') as directory:
    env = dict(os.environ, DATA_DIR=directory, DISABLE_COLLECTOR='true', DISABLE_TELEGRAM_RECEIVER='true',
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false', PUBLIC_ORIGIN=URL,
               ADMIN_PASSWORD='isolated-admin-password', VIEWER_PASSWORD='isolated-viewer-password', TEST_URL=URL,
               INVENTORY_CONTROL_PASSWORD='isolated-inventory-control-password')
    os.environ.update(env)
    from app import collector, db, production_shifts
    from app.energy import TZ, normalize
    db.initialize()
    day = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=2)
    with db.connect() as c:
        c.execute('UPDATE settings SET value=?', (json.dumps(db.settings(c) | {'tariff': 1000}),))
        start = (day + timedelta(hours=7)).timestamp()
        status = {'_updated': datetime.fromtimestamp(start, TZ).isoformat(),
                  '_dev_info': {'code': 'SPEM-003CEBEU', 'online': True},
                  'em:0': {'total_act_power': 40000}, 'emdata:0': {'total_act': 0}}
        collector.ingest(c, normalize('meter1', status, start))
        seed_shifts(c, day.date().isoformat(), start)
    env['TEST_DAY'] = day.date().isoformat()
    with open(Path(directory) / 'server.log', 'w+') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', str(PORT)],
                                  cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                try:
                    with urlopen(f'{URL}/shelly/', timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError('Local test server failed to start')
            subprocess.run(['node', 'tests/shift-rating-browser.mjs'], cwd=ROOT, env=env, check=True, timeout=180)
        finally:
            server.terminate()
            server.wait(timeout=10)
