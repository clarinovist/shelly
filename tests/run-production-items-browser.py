"""Run the workspace redesign against disposable SQLite; no external receivers."""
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

with tempfile.TemporaryDirectory(prefix='shelly-workspace-browser-') as directory:
    env = dict(os.environ, DATA_DIR=directory, DISABLE_COLLECTOR='true', DISABLE_TELEGRAM_RECEIVER='true',
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false', PUBLIC_ORIGIN='http://localhost:8097',
               ADMIN_PASSWORD='isolated-admin-password', VIEWER_PASSWORD='isolated-viewer-password',
               TEST_URL='http://localhost:8097', SHELLY_WORKFLOW_ENABLED='true', SHELLY_WORKFLOW_POSTING='false')
    os.environ.update(env)
    from app import db, collector
    from app.energy import TZ, normalize
    db.initialize()
    from app import production_workflow_schema
    with db.connect() as c:
        production_workflow_schema.install(c)
    day = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    with db.connect() as c:
        settings = db.settings(c) | {'tariff': 1500}
        c.execute('UPDATE settings SET value=?', (json.dumps(settings),))
        for hour in range(25):
            stamp = (day + timedelta(hours=hour)).timestamp()
            status = {'_updated': datetime.fromtimestamp(stamp, TZ).isoformat(),
                      '_dev_info': {'code': 'SPEM-003CEBEU', 'online': True},
                      'em:0': {'total_act_power': 2000, **{f'{p}_voltage': 230 for p in 'abc'}, **{f'{p}_current': 10 for p in 'abc'}},
                      'emdata:0': {'total_act': hour * 2000}, 'temperature:0': {'tC': 45}}
            collector.ingest(c, normalize('meter1', status, stamp))
    with open(Path(directory) / 'server.log', 'w+') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8097'], cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                try:
                    with urlopen('http://localhost:8097/shelly/', timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError('Local test server failed to start')
            subprocess.run(['node', 'tests/production-items-browser.mjs'], cwd=ROOT, env=env, check=True)
        finally:
            server.terminate()
            server.wait(timeout=10)
