"""Run multiple shift inputs against disposable SQLite; no external receivers."""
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
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false', PUBLIC_ORIGIN='http://localhost:8101',
               ADMIN_PASSWORD='isolated-admin-password', VIEWER_PASSWORD='isolated-viewer-password',
               TEST_URL='http://localhost:8101')
    os.environ.update(env)
    from app import db, collector
    from app.energy import TZ, normalize
    db.initialize()
    day = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=3)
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
    from app import production_shifts, production_items
    env['TEST_DAY'] = day.date().isoformat()
    with db.connect() as c:
        c.execute("INSERT INTO production_workers(name,active,updated) VALUES ('Fixture',1,0)")
        production_items.save_catalog(c,'Pelet A',True)
        production_shifts.create_schedule(c,env['TEST_DAY'],'00:00',2,'fixture',0,day.timestamp())
        c.execute('DELETE FROM energy_intervals')
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',day.timestamp(),day.timestamp()+43200,80))
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',day.timestamp()+86400,day.timestamp()+129600,80))
    with open(Path(directory) / 'server.log', 'w+') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8101'], cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                try:
                    with urlopen('http://localhost:8101/shelly/', timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError('Local test server failed to start')
            subprocess.run(['node', 'tests/production-accumulation-browser.mjs'], cwd=ROOT, env=env, check=True)
        finally:
            server.terminate()
            server.wait(timeout=10)
