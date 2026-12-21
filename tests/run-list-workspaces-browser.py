"""Read-only browser audit on disposable synthetic data. No production config is loaded."""
import os, sys, json, socket, subprocess, tempfile, time
from pathlib import Path
from datetime import datetime, timedelta
from urllib.request import urlopen
from cryptography.fernet import Fernet
ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / 'private' / 'list-workspaces-browser'
HERE.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT))
with socket.socket() as s:
    s.bind(('127.0.0.1', 8117))
with tempfile.TemporaryDirectory(prefix='shelly-layout-fixture-') as directory:
    env = dict(os.environ, DATA_DIR=directory, DISABLE_COLLECTOR='true', DISABLE_TELEGRAM_RECEIVER='true',
               ENCRYPTION_KEY=Fernet.generate_key().decode(), COOKIE_SECURE='false', PUBLIC_ORIGIN='http://localhost:8117',
               ADMIN_PASSWORD='isolated-admin-password', VIEWER_PASSWORD='isolated-viewer-password', TEST_URL='http://localhost:8117')
    os.environ.update(env)
    from app import db, collector, production_items
    from app.energy import TZ, normalize
    db.initialize()
    now = time.time()
    today = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    with db.connect() as c:
        c.execute('UPDATE settings SET value=?', (json.dumps(db.settings(c) | {'tariff': 1500, 'site_name': 'Audit sintetis — bukan data live'}),))
        # 30 complete calendar days plus today, hourly; last 24 hours every five minutes.
        stamps = {int((today-timedelta(days=30)+timedelta(hours=h)).timestamp()) for h in range(721)}
        stamps |= {int(now)-i*300 for i in range(289)}
        start = min(stamps)
        for stamp in sorted(stamps):
            status = {'_updated': datetime.fromtimestamp(stamp, TZ).isoformat(), '_dev_info': {'code':'SPEM-003CEBEU', 'online':True},
                      'em:0': {'total_act_power':1000, **{f'{p}_voltage':230 for p in 'abc'}, **{f'{p}_current':2 for p in 'abc'}},
                      'emdata:0': {'total_act':(stamp-start)/3600*1000}, 'temperature:0': {'tC':40}}
            collector.ingest(c, normalize('fixture-meter', status, stamp))
        for i in range(1,22):
            c.execute('INSERT INTO production_workers(id,name,active,updated) VALUES (?,?,?,?)', (i,f'Operator {i:02}',i%3!=0,now))
            c.execute('INSERT INTO production_items(id,name,active,updated) VALUES (?,?,?,?)', (i,f'Item {i:02}',i%3!=0,now))
            c.execute('INSERT INTO production_operators VALUES (?,?,?,?)', (str(100000+i),f'Pelapor {i:02}',i%3!=0,now))
            c.execute('INSERT INTO production_reporter_workers VALUES (?,?,?,?)', (str(100000+i),i,'fixture',now))
            c.execute('INSERT INTO telegram_owners(id,name,username,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,?,?,?,?,?,?)',
                      (i,f'Owner {i:02}',f'owner_{i:02}',str(200000+i),i%3!=0,'',now,now))
        schedules = {}
        for ago in range(29,-1,-1):
            day = today-timedelta(days=ago)
            sid = c.execute('INSERT INTO production_shift_schedules(effective_start,shift_count,start_minute,actor,created) VALUES (?,2,0,?,?)',
                            (int(day.timestamp()),'fixture',now)).lastrowid
            schedules[ago] = sid
        for i in range(1,1001):
            ago = (i-1)%28+1
            begin = today-timedelta(days=ago)+timedelta(hours=12 if i%2 else 0)
            ts = int(begin.timestamp()); worker = i%21+1
            c.execute('''INSERT INTO production_shift_entries(id,start,period_end,schedule_id,shift_number,operational_day,device,grams,
                         operator_id,operator_name,reported_by,actor,source,version,status,created,updated,request_key,request_fingerprint)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                      (i,ts,ts+43200,schedules[ago],2 if i%2 else 1,begin.date().isoformat(),'fixture-meter',100000,worker,f'Operator {worker:02}',
                       f'telegram:{100000+worker} (Pelapor {worker:02})','fixture','web',1,'cancelled' if i%10==0 else 'active',ts+43200,ts+43200,f'fixture-entry-{i}','fixture'))
            c.execute('INSERT INTO production_entry_items VALUES (?,?,?,?,?)',(i,0,1,'Item 01',100000))
        selected = c.execute('SELECT id FROM production_shift_entries ORDER BY start DESC,id DESC LIMIT 1').fetchone()[0]
        c.execute('UPDATE production_shift_entries SET version=40 WHERE id=?',(selected,))
        for i in range(1,41):
            c.execute('''INSERT INTO production_entry_audit(entry_id,version,before_grams,after_grams,before_items,after_items,before_status,after_status,actor,source,reason,created)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                      (selected,i,None if i==1 else 100000,100000,'[]','[]',None if i==1 else 'active','active','fixture','web','Catatan audit sintetis '+str(i),now-50+i))
        for i in range(125):
            c.execute('INSERT INTO alerts(device,kind,message,opened,resolved) VALUES (?,?,?,?,?)',
                      ('fixture-meter','power','Contoh alarm daya melewati batas — kejadian sintetis '+str(i+1),now-(125-i)*3600,
                       None if i==0 else now-(125-i)*3600+300))
        rows = production_items.history(c,(today-timedelta(days=29)).date().isoformat(),today.date().isoformat())
        assert rows['total']==1000 and len(rows['rows'])==25
        fixture_info = {'productionRecords':1000,'alerts':125,'activeAlerts':1,'schedules':30,'rosterSizeEach':21,'auditVersions':40,
                        'selectedAuditEntry':selected,'day':(today-timedelta(days=1)).date().isoformat()}
        (HERE/'fixture.json').write_text(json.dumps(fixture_info,indent=2))
    with (HERE/'server.log').open('w+') as log:
        server = subprocess.Popen([sys.executable,'-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8117'],cwd=ROOT,env=env,stdout=log,stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    log.seek(0); raise RuntimeError(log.read())
                try:
                    with urlopen('http://localhost:8117/shelly/',timeout=1) as response:
                        if response.status==200: break
                except OSError: time.sleep(.1)
            else: raise RuntimeError('Fixture did not start')
            subprocess.run(['node',str(ROOT/'tests/list-workspaces-browser.mjs')],cwd=ROOT,env=env,check=True,timeout=240)
        finally:
            server.terminate(); server.wait(timeout=10)
