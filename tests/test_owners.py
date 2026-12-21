import asyncio
import json
import time

import httpx
import pytest

from app import db, owners, security, collector, telegram_production
from test_app import client, login


def setup(c):
    config=db.settings(c)|{'telegram_token_encrypted':security.cipher().encrypt(b'98765:fake-token').decode(),'telegram_enabled':True,'telegram_chat_id':'123'}
    c.execute('UPDATE settings SET value=?',(json.dumps(config),))
    return config


def add(c,uid,name='Owner',active=True):
    return c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,?,?,?,?)',(name,uid,active,'98765',time.time(),time.time())).lastrowid


def test_owner_migration_preserves_settings_and_sent_history(client):
    with db.connect() as c:
        config=setup(c);before=c.execute('SELECT value FROM settings').fetchone()[0]
        db.set_meta(c,'telegram_owner_contact',{'id':'123','name':'Owner','username':'sampleowner'})
        db.set_meta(c,'telegram_bot_identity',{'id':98765})
        c.execute("DELETE FROM meta WHERE key='owner_contacts_v1'")
        c.execute("INSERT INTO alerts(device,kind,message,opened,notified) VALUES ('m','power','old',1,2)")
    db.initialize();db.initialize()
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM telegram_owners').fetchone()[0]==1
        assert c.execute('SELECT value FROM settings').fetchone()[0]==before
        assert c.execute('SELECT COUNT(*) FROM alert_batches').fetchone()[0]==1
        assert c.execute('SELECT sent FROM alert_deliveries').fetchone()[0]==2


def test_owner_drafts_roles_and_conflicts(client,monkeypatch):
    headers=login(client)
    with db.connect() as c:setup(c)
    draft=client.put('/shelly/api/owners',json={'name':'Doni','username':'@donidarmono'},headers=headers)
    assert draft.status_code==200
    d=draft.json();assert d['active']==0 and d['telegram_id'] is None
    assert client.put('/shelly/api/owners',json={'name':'Duplicate','username':'DONIDARMONO'},headers=headers).status_code==409
    assert client.put('/shelly/api/owners',json={'name':'X','active':True},headers=headers).status_code==400
    assert client.put('/shelly/api/owners',json={'name':'X','telegram_id':'98765','confirm_identity':True},headers=headers).status_code==400
    assert client.put('/shelly/api/owners',json={'name':'X','telegram_id':'456','active':True},headers=headers).status_code==400
    calls=[]
    async def verify(token,uid,username):calls.append((uid,username))
    monkeypatch.setattr(owners,'verify_contact',verify)
    body={'id':d['id'],'expected_updated':d['updated'],'name':'Doni','username':'donidarmono','telegram_id':'456','active':True,'confirm_identity':True}
    r=client.put('/shelly/api/owners',json=body,headers=headers)
    assert r.status_code==200 and calls==[('456','donidarmono')]
    assert client.put('/shelly/api/owners',json=body,headers=headers).status_code==409
    assert client.put('/shelly/api/production/operators',json={'telegram_id':'456','name':'Doni','active':True},headers=headers).status_code==400
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM production_operators').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM owner_audit').fetchone()[0]==2
    headers=login(client,'viewer')
    assert client.get('/shelly/api/owners').status_code==403
    assert client.put('/shelly/api/owners',json={'name':'No'},headers=headers).status_code==403
    assert client.post('/shelly/api/owners/1/test',headers=headers).status_code==403


def test_legacy_dedupe_deactivation_and_id_move(client,monkeypatch):
    headers=login(client)
    with db.connect() as c:
        config=setup(c);oid=add(c,'123');add(c,'456')
        assert owners.recipients(c,config)==['123','456']
        row=dict(c.execute('SELECT * FROM telegram_owners WHERE id=?',(oid,)).fetchone())
    body={k:row[k] for k in ('id','name','username','telegram_id') }|{'expected_updated':row['updated'],'active':False}
    assert client.put('/shelly/api/owners',json=body,headers=headers).status_code==200
    with db.connect() as c:
        assert owners.recipients(c,db.settings(c))==['456']
        row=dict(c.execute('SELECT * FROM telegram_owners WHERE id=?',(oid,)).fetchone())
    body.update(telegram_id=None,expected_updated=row['updated'])
    assert client.put('/shelly/api/owners',json=body,headers=headers).status_code==200
    with db.connect() as c:
        assert db.settings(c)['telegram_chat_id']==''
        assert owners.recipients(c,db.settings(c))==['456']


def test_inactive_reporter_does_not_revive_legacy_chat(client):
    with db.connect() as c:
        config = setup(c)
        c.execute('INSERT INTO production_operators(telegram_id,name,active,updated) VALUES (?,?,0,?)',
                  ('123', 'Former reporter', time.time()))
        assert owners.recipients(c, config) == []


def test_discovery_not_auto_approval_and_owner_cannot_input(client):
    now=time.time()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');setup(c);add(c,'123')
        c.execute('UPDATE production_config SET enabled=1')
        # Even an accidental operator registration must not bypass owner separation.
        c.execute('INSERT INTO production_operators VALUES (?,?,1,?)',('123','Owner',now))
        def update(i,uid,text):return {'update_id':i,'message':{'date':now,'text':text,'from':{'id':uid,'is_bot':False,'first_name':'Test','username':'donidarmono'},'chat':{'id':uid,'type':'private'}}}
        telegram_production.process_update(c,'98765',update(1,456,'/start'),now)
        assert c.execute('SELECT COUNT(*) FROM telegram_contacts').fetchone()[0]==1
        assert c.execute('SELECT COUNT(*) FROM telegram_owners').fetchone()[0]==1
        telegram_production.process_update(c,'98765',update(2,123,'/produksi'),now)
        assert c.execute('SELECT COUNT(*) FROM telegram_sessions').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        payload=json.loads(c.execute('SELECT payload FROM telegram_outbox ORDER BY id DESC LIMIT 1').fetchone()[0])
        assert 'owner' in payload['body']['text']


def test_multi_recipient_retry_only_failed_and_no_old_replay(client,monkeypatch):
    with db.connect() as c:
        setup(c);add(c,'123');add(c,'456')
        collector.condition(c,'meter','power',True,'Test',time.time(),0)
    sent=[];fail=True
    def handle(request):
        target=json.loads(request.content)['chat_id'];sent.append(target)
        return httpx.Response(400 if target=='456' and fail else 200,json={'ok':not(target=='456' and fail)})
    async def no_sleep(_):pass
    monkeypatch.setattr(collector.asyncio,'sleep',no_sleep)
    async def dispatch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:await collector.dispatch_notifications(http)
    asyncio.run(dispatch());assert sent==['123','456']
    asyncio.run(dispatch());assert sent==['123','456']
    with db.connect() as c:
        c.execute('UPDATE alert_deliveries SET attempted=0 WHERE recipient=?',('456',))
        add(c,'789')
    fail=False
    asyncio.run(dispatch());assert sent==['123','456','456']
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM alert_deliveries WHERE sent IS NOT NULL').fetchone()[0]==2
        assert c.execute('SELECT delivery_error FROM alerts').fetchone()[0] is None


def test_verify_rejects_username_mismatch_and_group(monkeypatch):
    from unittest.mock import patch
    async def run(result):
        original=httpx.AsyncClient
        with patch.object(owners.httpx,'AsyncClient',side_effect=lambda **kw:original(transport=httpx.MockTransport(lambda _:httpx.Response(200,json={'ok':True,'result':result})),**kw)):
            await owners.verify_contact('fake','456','donidarmono')
    for result in ({'id':456,'type':'private','username':'wrongname'},{'id':456,'type':'group','username':'donidarmono'}):
        with pytest.raises(Exception) as e:asyncio.run(run(result))
        assert e.value.status_code==400
