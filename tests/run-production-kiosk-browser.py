"""Disposable kiosk UI fixture. Collector and Telegram intake stay disabled."""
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
with tempfile.TemporaryDirectory(prefix='shelly-kiosk-browser-') as directory:
    env = dict(os.environ, DATA_DIR=directory, DISABLE_COLLECTOR='true', DISABLE_TELEGRAM_RECEIVER='true',
               SHELLY_WORKFLOW_ENABLED='false', SHELLY_WORKFLOW_POSTING='false',
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false',
               PUBLIC_ORIGIN='http://localhost:8114', ADMIN_PASSWORD='isolated-admin-password',
               VIEWER_PASSWORD='isolated-viewer-password', KIOSK_OPERATOR_PASSWORD='isolated-kiosk-password',
               TEST_URL='http://localhost:8114')
    os.environ.update(env)
    from app import collector, db, production_items, production_shifts as shifts
    from app.energy import TZ, normalize

    db.initialize()
    start = datetime.now(TZ).replace(minute=0, second=0, microsecond=0) - timedelta(hours=13)
    stamp = int(start.timestamp())
    with db.connect() as c:
        c.execute('UPDATE settings SET value=?', (json.dumps(db.settings(c) | {'tariff': 1500}),))
        status = {'_updated': start.isoformat(), '_dev_info': {'code': 'SPEM-003CEBEU', 'online': True},
                  'em:0': {'total_act_power': 2000}, 'emdata:0': {'total_act': 0}}
        collector.ingest(c, normalize('meter1', status, stamp))
        c.execute("UPDATE production_config SET device='meter1'")
        for name in ('Budi', 'Sari', 'Doni', 'Rudi'):
            c.execute('INSERT INTO production_workers(name,active,updated) VALUES (?,1,0)', (name,))
        for name in ('Pelet A', 'Pelet B', 'PP Sablon', 'PP Sablon D (Pilah)', 'PP Karung Srowol', 'PP Jasa Melindo'):
            production_items.save_catalog(c, name, True)
        shifts.create_schedule(c, start.date().isoformat(), start.strftime('%H:%M'), 2, 'fixture', 0, stamp)
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)', ('meter1', stamp, stamp + 3600, 10))
    with open(Path(directory) / 'server.log', 'w+') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8114'],
                                  cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    log.seek(0); raise RuntimeError(log.read())
                try:
                    with urlopen('http://localhost:8114/shelly/api/health', timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError('Disposable kiosk server did not start')
            subprocess.run(['node', 'tests/production-kiosk-browser.mjs'], cwd=ROOT, env=env, check=True)
        finally:
            server.terminate(); server.wait(timeout=10)
