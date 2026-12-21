"""Daily energy UI on disposable SQLite, never live data or external receivers."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from urllib.request import urlopen

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

with tempfile.TemporaryDirectory(prefix='shelly-daily-browser-') as directory:
    env = dict(os.environ, DATA_DIR=directory, DISABLE_COLLECTOR='true', DISABLE_TELEGRAM_RECEIVER='true',
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false', PUBLIC_ORIGIN='http://localhost:8098',
               ADMIN_PASSWORD='isolated-admin-password', VIEWER_PASSWORD='isolated-viewer-password', TEST_URL='http://localhost:8098')
    os.environ.update(env)
    from app import db, collector
    from app.energy import TZ, normalize
    db.initialize()
    today = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    with db.connect() as c:
        c.execute('UPDATE settings SET value=?', (json.dumps(db.settings(c) | {'tariff': 1000}),))
        # Two full days at 1kWh/hour; the older day is genuinely zero consumption.
        for hour in range(73):
            stamp = (today - timedelta(days=3) + timedelta(hours=hour)).timestamp()
            status = {'_updated': datetime.fromtimestamp(stamp, TZ).isoformat(),
                      '_dev_info': {'code': 'SPEM-003CEBEU', 'online': True},
                      'em:0': {'total_act_power': 1000}, 'emdata:0': {'total_act': max(0, hour-24) * 1000}}
            collector.ingest(c, normalize('meter1', status, stamp))
        # A partial commissioning day, a day with no usable coverage, and today so far.
        c.executemany('INSERT INTO daily VALUES (?,?,?,?,?,?)', [
            ('meter1', (today-timedelta(days=4)).date().isoformat(), 2, 7200, 0, 0),
            ('meter1', (today-timedelta(days=5)).date().isoformat(), 0, 0, 0, 1)])
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)', ('meter1', (today-timedelta(days=4)).timestamp(), (today-timedelta(days=4)+timedelta(hours=2)).timestamp(), 2))
        elapsed = min(3600, max(0, int(time.time()-today.timestamp())))
        if elapsed:
            c.execute('INSERT INTO daily VALUES (?,?,?,?,?,?)', ('meter1', today.date().isoformat(), elapsed/3600, elapsed, elapsed, 0))
            c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)', ('meter1', today.timestamp(), today.timestamp()+elapsed, elapsed/3600))
        # A second meter with a single reading and no counter delta.
        collector.ingest(c, normalize('meter2', status | {'_updated': datetime.now(TZ).isoformat()}, time.time()))
    with open(Path(directory) / 'server.log', 'w+') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8098'], cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    log.seek(0); raise RuntimeError(log.read())
                try:
                    with urlopen('http://localhost:8098/shelly/', timeout=1) as response:
                        if response.status == 200: break
                except OSError: time.sleep(.1)
            else: raise RuntimeError('Local test server failed to start')
            subprocess.run(['node', 'tests/daily-energy-browser.mjs'], cwd=ROOT, env=env, check=True)
        finally:
            server.terminate(); server.wait(timeout=10)
