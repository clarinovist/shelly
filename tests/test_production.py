import asyncio
import json
import time
from datetime import datetime

import httpx
import pytest

from app import db, production, telegram_production as bot, security
from app.energy import TZ
from test_app import client, login, sample
from app import collector


def yesterday_start():
    return int(datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()) - 86400


def seed(c, start, kwh=80, tariff=1500):
    c.execute('INSERT OR IGNORE INTO production_workers(id,name,active,updated) VALUES (1,?,1,?)', ('Budi', time.time()))
    collector.ingest(c, sample(start, 0))
    collector.ingest(c, sample(start + 3600, kwh * 1000))
    config = db.settings(c) | {'tariff': tariff}
    c.execute('UPDATE settings SET value=?', (json.dumps(config),))
    return config


@pytest.mark.parametrize('value,grams',[('1000',1000000),('1000,5',1000500),('1000.125',1000125),('0',0)])
def test_kg_parser(value, grams):
    assert production.parse_kg(value) == grams


@pytest.mark.parametrize('value',['1,000.5','1.000,5','-5','nan','Infinity','1000001','0.0001','1e3'])
def test_bad_kg(value):
    with pytest.raises(production.ProductionError): production.parse_kg(value)


def test_hour_alignment_and_future():
    now = time.time()
    local = datetime.fromtimestamp(now, TZ)
    with pytest.raises(production.ProductionError): production.hour_start(local.date().isoformat(),local.hour,now)
    with pytest.raises(production.ProductionError): production.hour_start('2026-99-99',1,now)
    with pytest.raises(production.ProductionError): production.hour_start('2020-01-01',1,now)


def test_record_metrics_duplicates_corrections_and_audit(client):
    start=yesterday_start()+14*3600
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        config=seed(c,start)
        record=production.save_record(c,start,1000000,'test','web',operator_id=1)
        with pytest.raises(production.ProductionError): production.save_record(c,start,999000,'test','web')
        with pytest.raises(production.ProductionError): production.save_record(c,start,999000,'test','web',expected_version=1)
        data=production.report(c,datetime.fromtimestamp(start,TZ).date().isoformat(),config)
        r=next(r for r in data['rows'] if r['start']==start)
        assert r['rp_per_kg']==120
        assert r['kwh_per_kg']==.08
        assert r['kg_per_kwh']==12.5
        assert r['estimated_seconds']==3600
        production.save_record(c,start,800000,'admin','web','Koreksi penimbangan',1)
        assert c.execute('SELECT COUNT(*) FROM production_audit').fetchone()[0]==2
        with pytest.raises(production.ProductionError): production.save_record(c,start,700000,'admin','web','stale edit',1)
        assert c.execute('SELECT grams FROM production_hours').fetchone()[0]==800000


def test_energy_clipping_tou_and_partial(client):
    start=yesterday_start()+16*3600
    with db.connect() as c:
        config=seed(c,start,100)|{'tariff_mode':'tou','tariff_lwbp':1000,'tariff_wbp':2000,'wbp_start':'16:30','wbp_end':'22:00'}
        energy=production.interval_energy(c,'meter1',start,start+3600,config)
        assert energy['lwbp_kwh']==50
        assert energy['wbp_kwh']==50
        assert energy['cost']==150000
        clipped=production.interval_energy(c,'meter1',start-1800,start+1800,config)
        assert clipped['kwh']==50
        assert clipped['covered_seconds']==1800
        assert clipped['cost'] is None
        assert production.metrics(100,clipped['kwh'],clipped['cost'],False)['kwh_per_kg'] is None


def test_zero_missing_and_weighted_summary(client):
    start=yesterday_start()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        config=seed(c,start,10)
        collector.ingest(c,sample(start+7200,30000))
        collector.ingest(c,sample(start+10800,40000))
        production.save_record(c,start,100000,'test','web',operator_id=1)
        production.save_record(c,start+3600,0,'test','web',operator_id=1)
        production.save_record(c,start+7200,300000,'test','web',operator_id=1)
        result=production.report(c,datetime.fromtimestamp(start,TZ).date().isoformat(),config)
        assert result['rows'][1]['kg']==0
        assert result['rows'][1]['rp_per_kg'] is None
        assert result['rows'][3]['kg'] is None
        assert result['summary']['kwh_per_kg']==pytest.approx(.1)
        assert result['summary']['rp_per_kg']==150
        assert result['summary']['missing_hours']==21


def test_no_meter_no_record_and_meter_change_keeps_old_identity(client):
    start=yesterday_start()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('INSERT INTO production_workers(id,name,active,updated) VALUES (1,?,1,?)', ('Budi', time.time()))
        with pytest.raises(production.ProductionError, match='meter'):production.save_record(c,start,1000,'test','web',operator_id=1)
        seed(c,start)
        production.save_record(c,start,1000,'test','web',operator_id=1)
        collector.ingest(c,sample(start,0)|{'id':'meter2'})
        c.execute("UPDATE production_config SET device='meter2'")
        r=production.save_record(c,start,2000,'test','web','Koreksi valid',1)
        assert r['device']=='meter1'


def test_production_api_permissions_and_versions(client):
    start=yesterday_start()+10*3600
    day=datetime.fromtimestamp(start,TZ).date().isoformat()
    with db.connect() as c:seed(c,start)
    headers=login(client,'viewer')
    assert client.get('/shelly/api/production/report?day='+day).status_code==200
    assert client.get('/shelly/api/production/config').status_code==403
    body={'day':day,'hour':10,'kg':'1000','operator_id':1}
    assert client.post('/shelly/api/production/records',json=body,headers=headers).status_code==403
    headers=login(client)
    assert client.post('/shelly/api/production/records',json=body,headers=headers).status_code==200
    assert client.post('/shelly/api/production/records',json=body,headers=headers).status_code==409
    assert client.post('/shelly/api/production/records',json=body|{'kg':'900','expected_version':1,'reason':'Koreksi timbangan'},headers=headers).status_code==200
    assert len(client.get(f'/shelly/api/production/audit?start={start}').json())==2
    assert client.get('/shelly/api/production/export?day='+day).status_code==200
    assert client.get('/shelly/api/production/report?days=999').status_code==422
    assert client.put('/shelly/api/production/config',json={'enabled':True},headers=headers).status_code==400
    assert client.put('/shelly/api/production/operators',json={'telegram_id':'123','name':'Operator','active':True},headers=headers).status_code==200


def setup_bot(c,start):
    seed(c,start)
    c.execute('INSERT INTO production_operators VALUES (?,?,1,?)',('123','Operator',time.time()))
    c.execute('INSERT INTO production_reporter_workers VALUES (?,?,?,?)', ('123',1,'fixture',time.time()))
    c.execute('UPDATE production_config SET enabled=1')


def update(uid,text,now,user='123',chat_type='private'):
    return {'update_id':uid,'message':{'message_id':uid,'date':now,'from':{'id':int(user),'is_bot':False},'chat':{'id':int(user),'type':chat_type},'text':text}}


def test_telegram_conversation_confirm_dedup_nonce_and_unauthorized(client):
    now=time.time();start=yesterday_start()+14*3600
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');setup_bot(c,start)
        bot.process_update(c,'bot',update(1,'/produksi',now,user='999'),now)
        assert c.execute('SELECT COUNT(*) FROM telegram_sessions').fetchone()[0]==0
        bot.process_update(c,'bot',update(2,'/produksi',now,chat_type='group'),now)
        bot.process_update(c,'bot',update(3,'/produksi',now-3600),now)
        assert c.execute('SELECT COUNT(*) FROM telegram_sessions').fetchone()[0]==0
        bot.process_update(c,'bot',update(4,'/periode',now),now)
        for uid,text in enumerate(['kemarin','14','1000'],6):bot.process_update(c,'bot',update(uid,text,now),now)
        session=c.execute('SELECT * FROM telegram_sessions').fetchone();assert session['stage']=='confirm'
        nonce=json.loads(session['data'])['nonce']
        cb={'update_id':9,'callback_query':{'id':'callback','from':{'id':123},'data':'prod:'+nonce,'message':{'chat':{'type':'private','id':123}}}}
        bot.process_update(c,'bot',cb,now)
        bot.process_update(c,'bot',cb,now)
        bot.process_update(c,'bot',cb|{'update_id':10},now)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==1
        assert c.execute('SELECT COUNT(*) FROM production_audit').fetchone()[0]==1
        assert c.execute('SELECT grams FROM production_hours').fetchone()[0]==1000000
        replies=[json.loads(r['payload'])['body'].get('text','') for r in c.execute('SELECT * FROM telegram_outbox')]
        assert any('Tersimpan' in text and 'Produk jadi baik: 1000 kg' in text for text in replies)
        assert all('Rp/kg' not in text and 'kWh' not in text and 'Biaya listrik' not in text for text in replies)
        bot.process_update(c,'bot',update(11,'/periode',now),now)
        for uid,text in enumerate(['kemarin','14'],13):bot.process_update(c,'bot',update(uid,text,now),now)
        assert 'sudah dilaporkan' in json.loads(c.execute('SELECT payload FROM telegram_outbox ORDER BY id DESC LIMIT 1').fetchone()[0])['body']['text']


def test_revoked_operator_and_expired_confirmation_cannot_save(client):
    now=time.time();start=yesterday_start()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');setup_bot(c,start)
        c.execute('INSERT INTO telegram_sessions VALUES (?,?,?,?,?)',('bot','123','confirm',json.dumps({'nonce':'abc','start':start,'grams':1000,'device':'meter1'}),now-1))
        cb={'update_id':1,'callback_query':{'id':'c','from':{'id':123},'data':'prod:abc','message':{'chat':{'type':'private','id':123}}}}
        bot.process_update(c,'bot',cb,now)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        c.execute('UPDATE production_operators SET active=0')
        c.execute('UPDATE telegram_sessions SET expires=?',(now+500,))
        bot.process_update(c,'bot',cb|{'update_id':2},now)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0


def test_reset_energy_suppresses_ratios_and_late_report_uses_chosen_hour(client):
    start=yesterday_start()+23*3600
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        config=seed(c,start,20)
        # Replace a complete interval with two measured segments around a reset gap.
        c.execute('DELETE FROM energy_intervals')
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',start,start+1200,5))
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',start+1800,start+3600,10))
        production.save_record(c,start,100000,'late operator','web',now=start+7200,operator_id=1)
        report=production.report(c,datetime.fromtimestamp(start,TZ).date().isoformat(),config,now=start+7200)
        r=report['rows'][23]
        assert r['kg']==100
        assert r['kwh']==15
        assert r['covered_seconds']==3000
        assert r['cost'] is None and r['rp_per_kg'] is None and r['kwh_per_kg'] is None


def test_polling_loop_mocked_persists_cursor_without_production_write(client):
    now=time.time()
    with db.connect() as c:
        setup_bot(c,yesterday_start())
        s=db.settings(c);s['telegram_token_encrypted']=security.cipher().encrypt(b'12345:fake-token').decode()
        c.execute('UPDATE settings SET value=?',(json.dumps(s),))
    calls=[]
    async def run():
        stop=asyncio.Event()
        def handler(request):
            calls.append(request.url.path.rsplit('/',1)[-1])
            if request.url.path.endswith('/getUpdates'):
                stop.set()
                return httpx.Response(200,json={'ok':True,'result':[update(1,'/id',now)]})
            return httpx.Response(200,json={'ok':True})
        original=bot.httpx.AsyncClient
        from unittest.mock import patch
        with patch.object(bot.httpx,'AsyncClient',side_effect=lambda **kwargs: original(transport=httpx.MockTransport(handler),**kwargs)):
            await bot.run(stop)
    asyncio.run(run())
    assert calls==['getUpdates','sendMessage']
    with db.connect() as c:
        assert c.execute('SELECT offset FROM telegram_cursors').fetchone()[0]==2
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert db.meta(c)['production_bot_error'] is None


def test_disabled_receiver_does_not_accept_updates(client):
    with db.connect() as c:
        bot.process_update(c,'bot',update(1,'/produksi',time.time()),time.time())
        assert c.execute('SELECT COUNT(*) FROM telegram_updates').fetchone()[0]==0


def test_durable_reply_dispatch_mocked_and_token_not_exposed(client):
    now=time.time()
    with db.connect() as c:
        setup_bot(c,yesterday_start())
        s=db.settings(c);s['telegram_token_encrypted']=security.cipher().encrypt(b'12345:test-secret').decode()
        c.execute('UPDATE settings SET value=?',(json.dumps(s),))
        bot.enqueue(c,'12345','123','Test reply',now)
    sent=[]
    def handler(request):
        sent.append(json.loads(request.content));return httpx.Response(200,json={'ok':True})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await bot.dispatch(client,'12345:test-secret','12345')
            await bot.dispatch(client,'12345:test-secret','12345')
    asyncio.run(run())
    assert len(sent)==1
    with db.connect() as c:
        assert 'test-secret' not in c.execute('SELECT payload FROM telegram_outbox').fetchone()[0]
