"""Disposable Aplikasi Gudang UI fixture. Collector and Telegram intake stay disabled; data lives in a temp dir."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
PORT = '8123'
BASE = f'http://localhost:{PORT}'
OPENING_DAY = '2026-01-01'
ARTICLES = (
    ('FIN-A', 'Pelet A', 'product', '20'),
    ('FIN-B', 'Pelet B', 'product', '5'),
    ('FIN-X', 'Pelet <b>X</b> "Q"', 'product', '9'),
    ('FIN-C', 'Pelet C', 'product', None),
    ('RAW-1', 'Bahan 1', 'material', '8'),
    ('AFL-1', 'Afal Campur', 'afal', '3'),
)
sys.path.insert(0, str(ROOT))


def seed(c, inventory, openings):
    """Schema v2 plus articles in kg with a dated opening balance; FIN-C stays unreconciled."""
    c.commit()
    for code, name, kind, opening in ARTICLES:
        c.execute('BEGIN IMMEDIATE')
        row = inventory.save_article(c, code, name, kind, 'web:admin', unit='kg' if opening else None)
        if opening:
            openings.save(c, row['id'], row['version'], OPENING_DAY, opening, 'web:admin', 'Saldo awal uji')
        c.commit()


def wait_for_server(server, log):
    for _ in range(100):
        if server.poll() is not None:
            log.seek(0)
            raise RuntimeError(log.read())
        try:
            with urlopen(f'{BASE}/shelly/api/health', timeout=1) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(.1)
    raise RuntimeError('Disposable gudang server did not start')


with tempfile.TemporaryDirectory(prefix='shelly-gudang-browser-') as directory:
    env = dict(os.environ, DATA_DIR=directory, DISABLE_COLLECTOR='true', DISABLE_TELEGRAM_RECEIVER='true',
               SHELLY_WORKFLOW_ENABLED='true', SHELLY_GUDANG_POSTING='true', SHELLY_WORKFLOW_POSTING='false',
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false', PUBLIC_ORIGIN=BASE,
               ADMIN_PASSWORD='isolated-admin-password', VIEWER_PASSWORD='isolated-viewer-password',
               GUDANG_ADMIN_PASSWORD='isolated-gudang-password', TEST_URL=BASE)
    os.environ.update(env)
    from app import db, production_inventory as inventory, production_openings as openings
    from app import production_workflow_schema as schema

    db.initialize()
    with db.connect() as c:
        schema.install(c)
        openings.install(c)
        seed(c, inventory, openings)
    with open(Path(directory) / 'server.log', 'w+') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', PORT],
                                  cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            wait_for_server(server, log)
            subprocess.run(['node', 'tests/gudang-browser.mjs'], cwd=ROOT, env=env, check=True)
        finally:
            server.terminate()
            server.wait(timeout=10)
