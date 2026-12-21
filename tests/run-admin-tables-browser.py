"""Disposable localhost8099, >20 rows per roster, no collector/Telegram network loops."""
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
    probe.bind(('127.0.0.1',8099))
with tempfile.TemporaryDirectory(prefix='shelly-admin-tables-') as directory:
    env = dict(os.environ, DATA_DIR=directory, DISABLE_COLLECTOR='true', DISABLE_TELEGRAM_RECEIVER='true',
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false', PUBLIC_ORIGIN='http://localhost:8099',
               ADMIN_PASSWORD='isolated-admin-password', VIEWER_PASSWORD='isolated-viewer-password', TEST_URL='http://localhost:8099')
    os.environ.update(env)
    from app import db
    db.initialize()
    now = time.time()
    with db.connect() as c:
        for i in range(1,22):
            c.execute('INSERT INTO production_workers(id,name,active,updated) VALUES (?,?,?,?)', (i,f'Operator {i:02}',i%3!=0,now))
            c.execute('INSERT INTO production_items(id,name,active,updated) VALUES (?,?,?,?)', (i,f'Item {i:02}',i%3!=0,now))
            c.execute('INSERT INTO production_operators VALUES (?,?,?,?)',(str(100000+i),f'Pelapor {i:02}',i%3!=0,now))
            c.execute('INSERT INTO production_reporter_workers VALUES (?,?,?,?)',(str(100000+i),i,'fixture',now))
            status=i%4
            c.execute('INSERT INTO telegram_owners(id,name,username,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,?,?,?,?,?,?)',
                      (i,f'Owner {i:02}',f'owner_{i:02}',None if status==2 else str(200000+i),status==1,'' if status!=3 else 'oldbot',now if status!=2 else None,now))
        c.execute("UPDATE production_workers SET name='<img src=x onerror=alert(1)>' WHERE id=20")
        c.execute('INSERT INTO telegram_contacts VALUES (?,?,?,?,?)',('', '777777', 'candidate_fixture', 'Candidate fixture', now))
    with open(Path(directory)/'server.log','w+') as log:
        server=subprocess.Popen([sys.executable,'-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8099'],cwd=ROOT,env=env,stdout=log,stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    log.seek(0);raise RuntimeError(log.read())
                try:
                    with urlopen('http://localhost:8099/shelly/',timeout=1) as response:
                        if response.status==200:break
                except OSError:time.sleep(.1)
            else:raise RuntimeError('Local fixture server unavailable')
            subprocess.run(['node','tests/admin-tables-browser.mjs'],cwd=ROOT,env=env,check=True)
        finally:
            server.terminate();server.wait(timeout=10)
