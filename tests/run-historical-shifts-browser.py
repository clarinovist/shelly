"""Disposable historic recap browser fixture. Never loads production env/data."""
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

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
with tempfile.TemporaryDirectory(prefix='historical-shift-browser-') as directory:
    env=dict(os.environ,DATA_DIR=directory,DISABLE_COLLECTOR='true',DISABLE_TELEGRAM_RECEIVER='true',
             ENCRYPTION_KEY=Fernet.generate_key().decode(),COOKIE_SECURE='false',PUBLIC_ORIGIN='http://localhost:8102',
             ADMIN_PASSWORD='isolated-admin-password',VIEWER_PASSWORD='isolated-viewer-password',TEST_URL='http://localhost:8102')
    os.environ.update(env)
    from app import db,collector,production,production_items,production_shifts
    from app.energy import TZ,normalize
    db.initialize()
    day=datetime.now(TZ).replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=2)
    start=int(day.timestamp());env['TEST_DAY']=day.date().isoformat()
    with db.connect() as c:
        c.execute('UPDATE settings SET value=?',(json.dumps(db.settings(c)|{'tariff':1500}),))
        sample={'_updated':day.isoformat(),'_dev_info':{'code':'SPEM-003CEBEU','online':True},
                'em:0':{'total_act_power':2000,**{f'{p}_voltage':230 for p in 'abc'},**{f'{p}_current':10 for p in 'abc'}},
                'emdata:0':{'total_act':0},'temperature:0':{'tC':45}}
        collector.ingest(c,normalize('meter1',sample,start))
        c.execute("INSERT INTO production_workers(name,active,updated) VALUES ('Fixture operator',1,0)")
        item=production_items.save_catalog(c,'Pelet A',True)
        for hour,grams in ((8,100000),(11,100000),(19,400000),(30,300000)):
            production.save_record(c,start+hour*3600,grams,'telegram:123 (Fixture)','telegram',operator_id=1,items=[{'item_id':item['id'],'grams':grams}])
        production_shifts.create_schedule(c,(day+timedelta(days=2)).date().isoformat(),'07:00',2,'fixture',0,start+2*86400)
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',start+7*3600,start+19*3600,80))
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',start+19*3600,start+31*3600,120))
    with open(Path(directory)/'server.log','w+') as log:
        server=subprocess.Popen([sys.executable,'-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8102'],cwd=ROOT,env=env,stdout=log,stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:log.seek(0);raise RuntimeError(log.read())
                try:
                    with urlopen('http://localhost:8102/shelly/',timeout=1) as response:
                        if response.status==200:break
                except OSError:time.sleep(.1)
            else:raise RuntimeError('Fixture failed to start')
            subprocess.run(['node','tests/historical-shifts-browser.mjs'],cwd=ROOT,env=env,check=True)
        finally:
            server.terminate();server.wait(timeout=10)
