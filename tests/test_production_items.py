"""Multi-item accounting/history/cancellation using disposable fixture databases."""
import json
from datetime import datetime

import pytest

from app import db, production, production_shifts as shifts
from app.energy import TZ
from test_app import client, login
from test_production import seed, yesterday_start


def module():
    from app import production_items
    return production_items


def setup(c):
    start = yesterday_start()
    day = datetime.fromtimestamp(start, TZ).date().isoformat()
    cfg = seed(c, start)
    schedule = shifts.create_schedule(c, day, '00:00', 2, 'admin', 0, start)
    period = shifts.resolve(c, day, 1, schedule['id'], start + 86400)
    c.execute('DELETE FROM energy_intervals')
    c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)', ('meter1', start, start + 43200, 120))
    items = module()
    a = items.save_catalog(c, 'Pelet A', True)
    b = items.save_catalog(c, 'Pelet B', True)
    lines = items.validate_lines(c, [{'item_id':a['id'], 'kg':'800,125'}, {'item_id':b['id'], 'kg':'450'}])
    return start, day, cfg, period, a, b, lines


def test_multi_items_atomic_sum_and_single_energy(client):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        start, day, cfg, p, a, b, lines = setup(c)
        row = shifts.save(c,p,1250125,'telegram:123 (Reporter)','telegram',operator_id=1,items=lines)
        assert row['grams']==1250125 and row['status']=='active'
        assert module().record_lines(c,start)==lines
        data=shifts.report(c,day,cfg,include_legacy=False)
        assert data['summary']['kg']==1250.125 and data['summary']['kwh']==120
        assert data['rows'][0]['items']==lines
        assert data['summary']['rp_per_kg']==pytest.approx(180000/1250.125)
        audit=c.execute('SELECT * FROM production_audit').fetchone()
        assert json.loads(audit['after_items'])==lines
        assert json.loads(audit['before_items'])==[]
        with pytest.raises(production.ProductionError):
            shifts.save(c,p,99,'admin','web',expected_version=1,reason='Bad sum guard',items=lines)
        assert c.execute('SELECT version FROM production_hours').fetchone()[0]==1


def test_item_snapshots_rename_deactivate_and_stale_updates(client):
    with db.connect() as c:
        start, day, cfg, p, a, b, lines=setup(c)
        shifts.save(c,p,1250125,'telegram:123 (Old name)','telegram',operator_id=1,items=lines)
        module().save_catalog(c,'Pelet A renamed',False,a['id'])
        with pytest.raises(production.ProductionError):module().validate_lines(c,lines)
        updated=module().validate_lines(c,[{'item_id':a['id'],'kg':'900'}, {'item_id':b['id'],'kg':'100'}],existing=lines)
        assert updated[0]['item_name']=='Pelet A'
        shifts.save(c,p,1000000,'web:admin','web','Koreksi item',1,items=updated)
        assert c.execute('SELECT reported_by FROM production_hours').fetchone()[0]=='telegram:123 (Old name)'
        with pytest.raises(production.ProductionError):shifts.save(c,p,1000000,'web:admin','web','Stale write',1,items=updated)
        with pytest.raises(production.ProductionError):shifts.save(c,p,900000,'web:admin','web','Old scalar client',2)
        assert module().record_lines(c,start)==updated


@pytest.mark.parametrize('lines',[
    [], [{'item_id':True,'kg':'1'}], [{'item_id':999,'kg':'1'}],
    [{'item_id':1,'kg':'-1'}], [{'item_id':1,'kg':'0.0001'}],
    [{'item_id':1,'kg':'1000000'}, {'item_id':2,'kg':'1'}],
    [{'item_id':1,'kg':'1'}, {'item_id':1,'kg':'2'}],
    [{'item_id':1,'grams':True}], [{'item_id':1,'grams':1.2}],
    [{'item_id':1,'grams':1,'item_name':'Forged name'}],
])
def test_item_lines_reject_invalid(client,lines):
    with db.connect() as c:
        setup(c)
        with pytest.raises(production.ProductionError):module().validate_lines(c,lines)


def test_cancel_preserves_original_data_audit_and_roles_excludes_metrics(client):
    with db.connect() as c:
        start,day,cfg,p,a,b,lines=setup(c)
        shifts.save(c,p,1250125,'telegram:123 (Yola)','telegram',operator_id=1,items=lines)
        users=[tuple(r) for r in c.execute('SELECT * FROM users')]
        workers=[tuple(r) for r in c.execute('SELECT * FROM production_workers')]
        row=module().cancel(c,start,1,'Dibatalkan atas permintaan pemilik','web:admin')
        assert row['status']=='cancelled' and row['version']==2 and row['grams']==1250125
        assert module().record_lines(c,start)==lines
        summary=shifts.report(c,day,cfg,include_legacy=False)['summary']
        assert summary['kg']==0 and summary['kwh']==0 and summary['reported_periods']==0
        assert summary['rp_per_kg'] is None
        report=shifts.report(c,day,cfg,include_legacy=False)['rows'][0]
        assert report['kg'] is None and report['status']=='cancelled' and report['can_input']  # New independent addition allowed, never revive cancelled input.
        audit=c.execute('SELECT * FROM production_audit ORDER BY version DESC').fetchone()
        assert audit['before_status']=='active' and audit['after_status']=='cancelled'
        assert audit['before_grams']==audit['after_grams']==1250125
        assert json.loads(audit['before_items'])==json.loads(audit['after_items'])==lines
        with pytest.raises(production.ProductionError):module().cancel(c,start,2,'Cancel again','web:admin')
        with pytest.raises(production.ProductionError):shifts.save(c,p,1250125,'admin','web','Cannot revive',2,items=lines)
        assert [tuple(r) for r in c.execute('SELECT * FROM users')]==users
        assert [tuple(r) for r in c.execute('SELECT * FROM production_workers')]==workers


def test_legacy_history_original_reporter_scope_pagination_and_cancel(client):
    start=yesterday_start();day=datetime.fromtimestamp(start,TZ).date().isoformat()
    with db.connect() as c:
        cfg=seed(c,start)
        production.save_record(c,start,1000,'telegram:123 (Old name)','telegram',operator_id=1)
        production.save_record(c,start+3600,2000,'telegram:1234 (Other)','telegram',operator_id=1)
        production.save_record(c,start,3000,'web:admin','web','Correction preserves origin',1)
        history=module().history(c,day,day,reporter_id='123')
        assert history['total']==1 and history['rows'][0]['grams']==3000
        assert history['rows'][0]['items']==[]
        assert not {'kwh','cost','rp_per_kg'} & history['rows'][0].keys()
        all_rows=module().history(c,day,day,limit=1)
        assert all_rows['total']==2 and len(all_rows['rows'])==1
        assert module().history(c,day,day,limit=1,offset=1)['rows'][0]['start']==start
        module().cancel(c,start,2,'Wrong output request','web:admin')
        assert module().history(c,day,day,status='cancelled')['total']==1
        assert module().history(c,day,day,status='active')['total']==1
        assert production.report(c,day,cfg)['rows'][0]['kg'] is None
        assert production.report(c,day,cfg)['summary']['kg']==2


def test_migration_does_not_invent_item_or_cancel_legacy(client):
    with db.connect() as c:
        seed(c,yesterday_start());production.save_record(c,yesterday_start(),1000,'original','web',operator_id=1)
        before=[tuple(r) for r in c.execute('SELECT * FROM production_hours')]
    db.initialize();db.initialize()
    with db.connect() as c:
        assert [tuple(r) for r in c.execute('SELECT * FROM production_hours')]==before
        assert module().catalog(c)==[] and module().record_lines(c,yesterday_start())==[]


def test_additive_migration_from_pre_items_database(client):
    start=yesterday_start()
    with db.connect() as c:
        seed(c,start);production.save_record(c,start,123000,'telegram:123 (Legacy)','telegram',operator_id=1)
        c.execute('DROP TABLE production_record_items');c.execute('DROP TABLE production_items')
        c.execute('ALTER TABLE production_hours DROP COLUMN status')
        for column in ('before_items','after_items','before_status','after_status'):
            c.execute('ALTER TABLE production_audit DROP COLUMN '+column)
        record=dict(c.execute('SELECT * FROM production_hours').fetchone())
        audit=dict(c.execute('SELECT * FROM production_audit').fetchone())
        config=c.execute('SELECT value FROM settings').fetchone()[0]
    db.initialize();db.initialize()
    with db.connect() as c:
        new=dict(c.execute('SELECT * FROM production_hours').fetchone())
        assert {k:new[k] for k in record}==record and new['status']=='active'
        new_audit=dict(c.execute('SELECT * FROM production_audit').fetchone())
        assert {k:new_audit[k] for k in audit}==audit
        assert new_audit['before_items']==new_audit['after_items']=='[]'
        assert module().catalog(c)==[] and module().record_lines(c,start)==[]
        assert c.execute('SELECT value FROM settings').fetchone()[0]==config


def test_zero_items_count_as_report_and_preserve_energy(client):
    with db.connect() as c:
        start,day,cfg,p,a,b,_=setup(c)
        zero=module().validate_lines(c,[{'item_id':a['id'],'kg':'0'}])
        shifts.save(c,p,0,'test','web',operator_id=1,items=zero)
        summary=shifts.report(c,day,cfg,include_legacy=False)['summary']
        assert summary['reported_periods']==1 and summary['kg']==0 and summary['kwh']==120
        assert summary['rp_per_kg'] is None and summary['kg_per_kwh']==0
        module().cancel(c,start,1,'Zero report invalid','admin')
        assert shifts.report(c,day,cfg,include_legacy=False)['summary']['kwh']==0


def test_catalog_constraints_and_range_filters(client):
    with db.connect() as c:
        start,day,cfg,p,a,b,lines=setup(c)
        for name in [' Pelet A ', '', 'bad\nname']:
            with pytest.raises(production.ProductionError):module().save_catalog(c,name,True)
        with pytest.raises(production.ProductionError):module().validate_lines(c,[{'item_id':a['id'],'kg':'1'}]*21)
        for args in [('2026-09-31',day),('2020-01-01','2026-01-01'),(day,'2020-01-01')]:
            with pytest.raises(production.ProductionError):module().history(c,*args)
        with pytest.raises(production.ProductionError):module().history(c,day,day,reporter_id='123%')
        with pytest.raises(production.ProductionError):module().cancel(c,2**100,1,'Not valid start','admin')
        shifts.save(c,p,1250125,'telegram:123 (Reporter)','telegram',operator_id=1,items=lines)
        assert module().history(c,day,day,item_id=a['id'])['total']==1
        assert module().history(c,day,day,item_id=999)['total']==0
        with pytest.raises(production.ProductionError):module().cancel(c,start,9,'Stale cancellation','admin')
        assert c.execute('SELECT version FROM production_hours').fetchone()[0]==1


def test_transaction_rolls_back_header_items_and_audit_on_write_failure(client):
    with db.connect() as c:
        start,day,cfg,p,a,b,lines=setup(c)
        c.execute("CREATE TRIGGER reject_items BEFORE INSERT ON production_record_items BEGIN SELECT RAISE(ABORT,'fixture failure'); END")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError), db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        shifts.save(c,p,1250125,'admin','web',operator_id=1,items=lines)
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM production_audit').fetchone()[0]==0
        assert module().record_lines(c,start)==[]


def test_concurrent_cancellation_only_one_version_commits(client):
    from concurrent.futures import ThreadPoolExecutor
    with db.connect() as c:
        start,day,cfg,p,a,b,lines=setup(c)
        shifts.save(c,p,1250125,'telegram:123 (Yola)','telegram',operator_id=1,items=lines)
    def attempt():
        try:
            with db.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                module().cancel(c,start,1,'Concurrent cancel request','web:admin')
            return True
        except production.ProductionError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _:attempt(),range(2)))==[False,True]
    with db.connect() as c:
        assert c.execute('SELECT version FROM production_hours').fetchone()[0]==2
        assert c.execute('SELECT COUNT(*) FROM production_audit').fetchone()[0]==2
        assert len(module().record_lines(c,start))==2


def test_history_export_formula_safe_and_new_scalar_cannot_bypass_catalog(client):
    with db.connect() as c:
        start,day,cfg,p,a,b,lines=setup(c)
        module().save_catalog(c,'=HYPERLINK("bad")',True,a['id'])
    headers=login(client)
    body={'day':day,'shift_number':1,'schedule_id':p['schedule_id'],'operator_id':1,'kg':'1'}
    assert client.post('/shelly/api/production/shifts/records',json=body,headers=headers).status_code==409
    line={'item_id':a['id'],'kg':'1'}
    assert client.post('/shelly/api/production/shifts/records',json=body|{'items':[line],'kg':'2'},headers=headers).status_code==409
    assert client.post('/shelly/api/production/shifts/records',json=body|{'items':[line]},headers=headers).status_code==200
    import csv,io
    text=client.get(f'/shelly/api/production/history/export?start_day={day}&end_day={day}').text
    row=list(csv.DictReader(io.StringIO(text.lstrip('\ufeff'))))[0]
    assert row['rincian_item'].startswith("'=HYPERLINK")
    assert client.post(f'/shelly/api/production/records/{2**100}/cancel',json={'expected_version':1,'reason':'invalid start'},headers=headers).status_code==409


def test_api_items_history_cancellation_csrf_viewer_and_export(client):
    with db.connect() as c:
        start,day,cfg,p,a,b,lines=setup(c)
    headers=login(client)
    body={'day':day,'shift_number':1,'schedule_id':p['schedule_id'],'operator_id':1,
          'items':[{'item_id':a['id'],'kg':'800'},{'item_id':b['id'],'kg':'450'}]}
    r=client.post('/shelly/api/production/shifts/records',json=body,headers=headers)
    assert r.status_code==200,r.text
    assert r.json()['grams']==1250000
    assert client.get('/shelly/api/production/items').status_code==200
    history_url=f'/shelly/api/production/history?start_day={day}&end_day={day}'
    assert client.get(history_url+'&item_id='+str(a['id'])).json()['total']==1
    cancel_url=f'/shelly/api/production/records/{start}/cancel'
    payload={'expected_version':1,'reason':'Permintaan pembatalan'}
    assert client.post(cancel_url,json=payload).status_code==403
    viewer=login(client,'viewer')
    assert client.get(history_url).status_code==200
    assert client.post(cancel_url,json=payload,headers=viewer).status_code==403
    assert client.put('/shelly/api/production/items',json={'name':'No access'},headers=viewer).status_code==403
    headers=login(client)
    assert client.post(cancel_url,json=payload,headers=headers).status_code==200
    assert client.post(cancel_url,json=payload,headers=headers).status_code==409
    assert client.get(history_url+'&status=cancelled').json()['rows'][0]['grams']==1250000
    exported=client.get(f'/shelly/api/production/history/export?start_day={day}&end_day={day}').text
    assert 'cancelled' in exported and 'Pelet A' in exported and 'Pelet B' in exported
    assert client.get('/shelly/api/production/history?limit=9999').status_code==422
