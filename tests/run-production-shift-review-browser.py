"""Run local browser regression with disposable data and no collector/Telegram.
Requires Chrome CDP on 9223 and the browser-tools Puppeteer dependency.
"""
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

with tempfile.TemporaryDirectory(prefix='shelly-worker-browser-') as directory:
    env = dict(os.environ, DATA_DIR=directory, DISABLE_COLLECTOR='true', DISABLE_TELEGRAM_RECEIVER='true',
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false', PUBLIC_ORIGIN='http://localhost:8096',
               ADMIN_PASSWORD='isolated-admin-password', VIEWER_PASSWORD='isolated-viewer-password',
               TEST_ADMIN_PASSWORD='isolated-admin-password', TEST_VIEWER_PASSWORD='isolated-viewer-password',
               TEST_URL='http://localhost:8096')
    os.environ.update(env)
    from app import db, collector, production, production_shifts
    from app.energy import TZ, normalize
    db.initialize()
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
    with db.connect() as c:
        c.execute("INSERT INTO production_workers(name,active,updated) VALUES ('Fixture',1,?)",(time.time(),))
        production.save_record(c,int(day.timestamp())+5*3600,1000,'fixture','web',operator_id=1)
        schedule=production_shifts.create_schedule(c,day.date().isoformat(),'07:00',2,'fixture',0,now=day.timestamp())
        period=production_shifts.resolve(c,day.date().isoformat(),1,schedule['id'])
        production_shifts.save(c,period,2000,'fixture','web',operator_id=1)
    with open(Path(directory) / 'server.log', 'w+') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8096'], cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                try:
                    with urlopen('http://localhost:8096/shelly/', timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError('Local test server failed to start')
            subprocess.run(['node', 'tests/production-shift-review-browser.mjs'], cwd=ROOT, env=env, check=True)
        finally:
            server.terminate()
            server.wait(timeout=10)
