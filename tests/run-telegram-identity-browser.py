"""Local-only identity form regression; throwaway DB/key, network loops off."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
with socket.socket() as probe:
    probe.bind(('127.0.0.1', 8098))  # Fail rather than reuse another server.
with tempfile.TemporaryDirectory(prefix='shelly-identity-browser-') as directory:
    env = dict(os.environ, DATA_DIR=directory, DISABLE_COLLECTOR='true', DISABLE_TELEGRAM_RECEIVER='true',
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false', PUBLIC_ORIGIN='http://localhost:8098',
               ADMIN_PASSWORD='isolated-admin-password', VIEWER_PASSWORD='isolated-viewer-password', TEST_URL='http://localhost:8098')
    os.environ.update(env)
    from app import db
    db.initialize()
    with db.connect() as c:
        c.executemany('INSERT INTO production_workers(id,name,active,updated) VALUES (?,?,1,?)',
                      [(1,'Budi fixture',time.time()),(2,'Sari fixture',time.time())])
    with open(Path(directory) / 'server.log', 'w+') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host','127.0.0.1','--port','8098'], cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                try:
                    with urlopen('http://localhost:8098/shelly/',timeout=1) as response:
                        if response.status == 200: break
                except OSError: time.sleep(.1)
            else: raise RuntimeError('Local server failed to start')
            subprocess.run(['node','tests/telegram-identity-browser.mjs'],cwd=ROOT,env=env,check=True)
        finally:
            server.terminate()
            server.wait(timeout=10)
