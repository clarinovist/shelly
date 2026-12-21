"""UX Plan A layout gate: disposable SQLite, admin energy data and kiosk production fixture."""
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
PORT = '8121'
ORIGIN = f'http://localhost:{PORT}'
KIOSK_WORKERS = ('Budi', 'Sari', 'Doni', 'Rudi')
KIOSK_ITEMS = ('Pelet A', 'Pelet B', 'PP Sablon', 'PP Sablon D (Pilah)', 'PP Karung Srowol', 'PP Jasa Melindo')
SEED_CHANNELS = (('web:admin', 'web'), ('web:operator-produksi', 'kiosk'), ('telegram:123 (Budi Purnama)', 'telegram'))
REPORTS_PER_CHANNEL = 2
SEED_BASE_GRAMS = 1000
SERVER_START_TRIES = 100
SERVER_START_WAIT_SECONDS = .1
BROWSER_TEST_TIMEOUT_SECONDS = 540

with tempfile.TemporaryDirectory(prefix='shelly-ux-layout-browser-') as directory:
    env = dict(os.environ, DATA_DIR=directory, DISABLE_COLLECTOR='true', DISABLE_TELEGRAM_RECEIVER='true',
               SHELLY_WORKFLOW_ENABLED='false', SHELLY_WORKFLOW_POSTING='false',
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false',
               PUBLIC_ORIGIN=ORIGIN, ADMIN_PASSWORD='isolated-admin-password',
               VIEWER_PASSWORD='isolated-viewer-password', KIOSK_OPERATOR_PASSWORD='isolated-kiosk-password',
               TEST_URL=ORIGIN)
    os.environ.update(env)
    from app import collector, db, production_entries, production_items, production_shifts as shifts
    from app.energy import TZ, normalize

    db.initialize()
    day = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    env['TEST_DAY'] = day.date().isoformat()
    with db.connect() as c:
        c.execute('UPDATE settings SET value=?', (json.dumps(db.settings(c) | {'tariff': 1500}),))
        # Hourly readings from yesterday, then one reading at the current time so the sample is fresh (no stale banner).
        def status_at(stamp, total_act):
            return {'_updated': datetime.fromtimestamp(stamp, TZ).isoformat(),
                    '_dev_info': {'code': 'SPEM-003CEBEU', 'online': True},
                    'em:0': {'total_act_power': 2000, **{f'{p}_voltage': 230 for p in 'abc'}, **{f'{p}_current': 10 for p in 'abc'}},
                    'emdata:0': {'total_act': total_act}, 'temperature:0': {'tC': 45}}
        stamps = [(day + timedelta(hours=hour)).timestamp() for hour in range(25)] + [datetime.now(TZ).timestamp()]
        for stamp in stamps:
            total_act = round((stamp - day.timestamp()) / 3600 * 2000)
            collector.ingest(c, normalize('meter1', status_at(stamp, total_act), stamp))
        c.execute("UPDATE production_config SET device='meter1'")
        worker_ids = [c.execute('INSERT INTO production_workers(name,active,updated) VALUES (?,1,0)', (name,)).lastrowid for name in KIOSK_WORKERS]
        item_ids = [production_items.save_catalog(c, name, True)['id'] for name in KIOSK_ITEMS]
        schedule = shifts.create_schedule(c, env['TEST_DAY'], '00:00', 2, 'fixture', 0, day.timestamp())
        # Two finished shifts on the fixture day; every shift gets reports from all three channels.
        for shift_number in (1, 2):
            period = shifts.resolve(c, env['TEST_DAY'], shift_number, schedule['id'])
            for report in range(REPORTS_PER_CHANNEL):
                for channel, (actor, source) in enumerate(SEED_CHANNELS):
                    slot = report * len(SEED_CHANNELS) + channel
                    grams = SEED_BASE_GRAMS + 250 * slot + 100 * shift_number
                    production_entries.create(c, period, grams, actor, source, f'ux-layout-{shift_number}-{source}-{report}',
                                              operator_id=worker_ids[channel % len(worker_ids)],
                                              items=[{'item_id': item_ids[slot % len(item_ids)], 'grams': grams}])
    with open(Path(directory) / 'server.log', 'w+') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', PORT],
                                  cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            for _ in range(SERVER_START_TRIES):
                if server.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                try:
                    with urlopen(f'{ORIGIN}/shelly/api/health', timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(SERVER_START_WAIT_SECONDS)
            else:
                raise RuntimeError('UX layout fixture server did not start')
            subprocess.run(['node', 'tests/ux-layout-browser.mjs'], cwd=ROOT, env=env, check=True,
                           timeout=BROWSER_TEST_TIMEOUT_SECONDS)
        finally:
            server.terminate()
            server.wait(timeout=10)
