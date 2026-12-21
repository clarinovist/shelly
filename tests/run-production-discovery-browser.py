"""Production disclosure regression on disposable localhost:8095; never live env."""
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
phase = sys.argv[1] if len(sys.argv) > 1 else 'after'
assert phase in ('before', 'after')
with socket.socket() as check:
    check.bind(('127.0.0.1', 8095))  # Fail rather than reuse another session's server.

with tempfile.TemporaryDirectory(prefix='shelly-discovery-browser-') as directory:
    env = dict(os.environ, DATA_DIR=directory, DISABLE_COLLECTOR='true', DISABLE_TELEGRAM_RECEIVER='true',
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false', PUBLIC_ORIGIN='http://localhost:8095',
               ADMIN_PASSWORD='discovery-test-admin', VIEWER_PASSWORD='discovery-test-viewer',
               TEST_ADMIN_PASSWORD='discovery-test-admin', TEST_VIEWER_PASSWORD='discovery-test-viewer',
               DISCOVERY_PHASE=phase)
    os.environ.update(env)
    from app import db, collector
    from app.energy import TZ, normalize
    db.initialize()
    day = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    with db.connect() as c:
        c.execute('UPDATE settings SET value=?', (json.dumps(db.settings(c) | {'tariff': 1500}),))
        for hour in range(25):
            stamp = (day + timedelta(hours=hour)).timestamp()
            payload = {'_updated': datetime.fromtimestamp(stamp, TZ).isoformat(),
                       '_dev_info': {'code': 'SPEM-003CEBEU', 'online': True},
                       'em:0': {'total_act_power': 2000, **{f'{p}_voltage': 230 for p in 'abc'}, **{f'{p}_current': 10 for p in 'abc'}},
                       'emdata:0': {'total_act': hour * 2000}, 'temperature:0': {'tC': 45}}
            collector.ingest(c, normalize('meter1', payload, stamp))
    with open(Path(directory) / 'server.log', 'w+') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8095'], cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                try:
                    with urlopen('http://localhost:8095/shelly/', timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError('Disposable server did not start')
            subprocess.run(['node', 'tests/production-discovery-browser.mjs'], cwd=ROOT, env=env, check=True)
        finally:
            server.terminate()
            server.wait(timeout=10)
