"""Local-only workflow harness; does not touch the application's data directory."""
import os
import json
from datetime import datetime, timedelta
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BROWSER_TEST = os.environ.get('WORKFLOW_BROWSER_TEST', 'tests/production-workflow-browser.mjs')

with tempfile.TemporaryDirectory(prefix='shelly-workflow-test-') as directory:
    env = {**os.environ, 'DATA_DIR': directory, 'DISABLE_COLLECTOR': 'true', 'DISABLE_TELEGRAM_RECEIVER': 'true',
           'SHELLY_WORKFLOW_ENABLED': 'true', 'SHELLY_WORKFLOW_POSTING': 'false',
           'ENCRYPTION_KEY': Fernet.generate_key().decode(), 'COOKIE_SECURE': 'false',
           'PUBLIC_ORIGIN': 'http://localhost:8113', 'TEST_URL': 'http://localhost:8113',
           'ADMIN_PASSWORD': secrets.token_urlsafe(24), 'VIEWER_PASSWORD': secrets.token_urlsafe(24),
           'INVENTORY_CONTROL_PASSWORD': secrets.token_urlsafe(24)}
    os.environ.update(env)
    from app import db, production_openings, production_workflow_schema
    db.initialize()
    import workflow_browser_seed as seed  # after the disposable environment is set: it imports app modules
    from app import collector, production_shifts, production_items, production_entries
    from app.energy import TZ, normalize
    day = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    env['TEST_DAY'] = day.date().isoformat()
    with db.connect() as c:
        production_workflow_schema.install(c)
        production_openings.install(c)
        c.execute('BEGIN IMMEDIATE')
        c.execute('UPDATE settings SET value=?', (json.dumps(db.settings(c) | {'tariff': 1500}),))
        for hour in range(25):
            stamp = (day + timedelta(hours=hour)).timestamp()
            status = {'_updated': datetime.fromtimestamp(stamp, TZ).isoformat(),
                      '_dev_info': {'code': 'SPEM-003CEBEU', 'online': True},
                      'em:0': {'total_act_power': 2000}, 'emdata:0': {'total_act': hour * 2000}}
            collector.ingest(c, normalize('meter1', status, stamp))
        c.execute("INSERT INTO production_workers(name,active,updated) VALUES ('Operator uji',1,0)")
        item = production_items.save_catalog(c, 'Pelet laporan', True)
        schedule = production_shifts.create_schedule(c, env['TEST_DAY'], '00:00', 2, 'fixture', 0, day.timestamp())
        period = production_shifts.resolve(c, env['TEST_DAY'], 1, schedule['id'])
        production_entries.create(c, period, 10000, 'web:fixture', 'web', 'existing-report-0001',
                                  operator_id=1, items=[{'item_id': item['id'], 'grams': 10000}])
        # History harnesses only read; their documents are seeded here the way the product itself books them.
        # Other harnesses (for example the goods catalog) start from the base fixture alone.
        if BROWSER_TEST in seed.SEEDS:
            os.environ['SHELLY_GUDANG_POSTING'] = 'true'  # this process only; the server below gets the explicit env
            try:
                seed.SEEDS[BROWSER_TEST](c, seed.context(env['TEST_DAY'], item, period, schedule['id']))
            finally:
                del os.environ['SHELLY_GUDANG_POSTING']
    with open(Path(directory) / 'server.log', 'w+') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8113'],
                                  cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError('Disposable workflow server failed to start')
                try:
                    with urlopen(env['TEST_URL'] + '/shelly/', timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError('Disposable server readiness timeout')
            subprocess.run(['node', BROWSER_TEST], cwd=ROOT, env=env, check=True)
        finally:
            server.terminate()
            server.wait(timeout=10)
