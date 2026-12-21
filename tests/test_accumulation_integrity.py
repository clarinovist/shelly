"""Failure paths, isolation, boundaries and migration for shift additions."""
import concurrent.futures
import pytest

from app import db, production, production_entries as entries, production_items, production_shifts as shifts
from test_app import client, login
from test_production_accumulation import fixture, submit


def test_concurrent_same_request_commits_once_and_different_inputs_accumulate(client):
    with db.connect() as c:
        day,start,s,cfg=fixture(c);p=shifts.resolve(c,day,1,s['id'])
    def save(key):
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            return entries.create(c,p,1000,'web:admin','web',key,operator_id=1)['id']
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        ids=list(pool.map(save,['same-request-0001']*4))
        others=list(pool.map(save,[f'other-request-{i:04d}' for i in range(4)]))
    assert len(set(ids))==1 and len(set(others))==4
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM production_entry_audit').fetchone()[0]==5
        row=shifts.report(c,day,cfg,include_legacy=False)['rows'][0]
        assert row['kg']==5 and row['kwh']==80


def test_all_cancelled_zero_and_partial_energy(client):
    with db.connect() as c:
        day,start,s,cfg=fixture(c);p=shifts.resolve(c,day,1,s['id'])
        r=entries.create(c,p,1000,'web:admin','web','initial-request-1',operator_id=1)
        entries.revise(c,r['id'],None,'web:admin',1,'Input salah',cancel=True)
        report=shifts.report(c,day,cfg,include_legacy=False)
        assert report['rows'][0]['kg'] is None and report['rows'][0]['status']=='cancelled'
        assert report['summary']['reported_periods']==0 and report['summary']['rp_per_kg'] is None
        assert report['summary']['missing_periods']<=1
        entries.create(c,p,0,'web:admin','web','zero-request-001',operator_id=1)
        row=shifts.report(c,day,cfg,include_legacy=False)['rows'][0]
        assert row['kg']==0 and row['kg_per_kwh']==0 and row['rp_per_kg'] is None
        c.execute('DELETE FROM energy_intervals')
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',start,start+3600,10))
        entries.create(c,p,1000,'web:admin','web','partial-request1',operator_id=1)
        report=shifts.report(c,day,cfg,include_legacy=False)
        assert report['rows'][0]['kwh']==10 and report['rows'][0]['rp_per_kg'] is None
        assert report['summary']['cost'] is None and not report['summary']['complete']


def test_new_entry_revalidates_catalog_but_retry_survives_rename_and_edit(client):
    with db.connect() as c:
        day,start,s,cfg=fixture(c);p=shifts.resolve(c,day,1,s['id'])
        item=production_items.save_catalog(c,'Original',True)
        values=[{'item_id':item['id'],'kg':'10'}]
        r=entries.create(c,p,10000,'web:admin','web','catalog-request1',operator_id=1,items=values)
        production_items.save_catalog(c,'Renamed',False,item['id'])
        entries.revise(c,r['id'],8000,'web:admin',1,'Koreksi item',items=[{'item_id':item['id'],'kg':'8'}])
        retry=entries.create(c,p,10000,'web:admin','web','catalog-request1',operator_id=1,items=values)
        assert retry['id']==r['id'] and retry['grams']==8000 and retry['items'][0]['item_name']=='Original'
        with pytest.raises(production.ProductionError):
            entries.create(c,p,10000,'web:admin','web','catalog-request2',operator_id=1,items=values)
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==1


def test_meter_and_legacy_writer_guards(client):
    with db.connect() as c:
        day,start,s,cfg=fixture(c);p=shifts.resolve(c,day,1,s['id'])
        entries.create(c,p,1000,'web:admin','web','meter-request-01',operator_id=1)
        with pytest.raises(production.ProductionError):shifts.save(c,p,2000,'web:admin','web',operator_id=1)
        # Missing configured meter is also rejected before any input/audit write.
        c.execute("UPDATE production_config SET device='missing'")
        with pytest.raises(production.ProductionError):entries.create(c,p,1000,'web:admin','web','meter-request-02',operator_id=1)
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==1


def test_failure_rolls_back_entry_items_and_audit(client):
    with db.connect() as c:
        day,start,s,cfg=fixture(c);p=shifts.resolve(c,day,1,s['id'])
    with pytest.raises(RuntimeError):
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            entries.create(c,p,1000,'web:admin','web','rollback-request',operator_id=1)
            raise RuntimeError('transaction failed')
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM production_entry_audit').fetchone()[0]==0


def test_overnight_tou_range_and_no_future_input(client):
    with db.connect() as c:
        day,start,s,cfg=fixture(c)
        cfg=cfg|{'tariff_mode':'tou','tariff_lwbp':1000,'tariff_wbp':2000,'wbp_start':'18:00','wbp_end':'22:00'}
        p=shifts.resolve(c,day,2,s['id'],now=start+86400)
        with pytest.raises(production.ProductionError,match='belum dimulai'):
            entries.create(c,p,1000,'web:admin','web','future-key00001',operator_id=1,now=p['start']-1)
        c.execute('DELETE FROM energy_intervals')
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',p['start'],p['end'],120))
        for key in ('overnight-key001','overnight-key002'):
            entries.create(c,p,100000,'web:admin','web',key,operator_id=1,now=p['end'])
        report=shifts.report(c,day,cfg,days=2,now=start+2*86400,include_legacy=False)
        row=next(r for r in report['rows'] if r['start']==p['start'])
        assert row['kg']==200 and row['kwh']==120 and row['cost']==150000
        assert row['rp_per_kg']==750 and report['summary']['kwh']==120


def test_additive_migration_and_nonproduction_tables_unchanged(client):
    with db.connect() as c:
        day,start,s,cfg=fixture(c)
        old=shifts.save(c,shifts.resolve(c,day,1,s['id']),1000,'original','web',operator_id=1)
        # Simulate the pre-entry schema, retaining every original table.
        for table in ('production_entry_audit','production_entry_items','production_shift_entries'):
            c.execute('DROP TABLE '+table)
        tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        before={name:[tuple(r) for r in c.execute('SELECT * FROM '+name)] for name in tables}
    db.initialize();db.initialize()
    with db.connect() as c:
        assert {name:[tuple(r) for r in c.execute('SELECT * FROM '+name)] for name in tables}==before
        p=shifts.resolve(c,day,1,s['id'])
        r=entries.create(c,p,1000,'web:admin','web','isolation-key001',operator_id=1)
        entries.revise(c,r['id'],2000,'web:admin',1,'Koreksi input')
        entries.revise(c,r['id'],None,'web:admin',2,'Batalkan input',cancel=True)
        assert {name:[tuple(r) for r in c.execute('SELECT * FROM '+name)] for name in tables}==before
        assert c.execute('PRAGMA quick_check').fetchone()[0]=='ok'
        assert not c.execute('PRAGMA foreign_key_check').fetchall()


def test_viewer_cannot_correct_cancel_or_read_audit(client):
    with db.connect() as c:day,start,s,cfg=fixture(c)
    headers=login(client)
    eid=submit(client,headers,day,s['id'],'10','admin-input-0001').json()['id']
    headers=login(client,'viewer')
    assert client.put(f'/shelly/api/production/shifts/entries/{eid}',headers=headers,json={'kg':'20','expected_version':1,'reason':'Viewer denied'}).status_code==403
    assert client.post(f'/shelly/api/production/shifts/entries/{eid}/cancel',headers=headers,json={'expected_version':1,'reason':'Viewer denied'}).status_code==403
    assert client.get(f'/shelly/api/production/shifts/entries/{eid}/audit').status_code==403
    assert client.get('/shelly/api/production/history').json()['total']==1
