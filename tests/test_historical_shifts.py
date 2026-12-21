"""Read-only historical shift projection; original records and schedule never rewritten."""
import csv
import io
from datetime import datetime

import pytest

from app import db, production, production_items, production_shifts as shifts
from app.energy import TZ
from test_app import client, login
from test_production import seed, yesterday_start


def day(stamp):
    return datetime.fromtimestamp(stamp,TZ).date().isoformat()


def setup(c, hours=(8,11), grams=(100000,100000), count=2, clock='07:00'):
    base=yesterday_start()-2*86400
    cfg=seed(c,base)
    for hour,weight in zip(hours,grams):
        production.save_record(c,base+hour*3600,weight,'telegram:123 (Fixture)','telegram',operator_id=1)
    schedule=shifts.create_schedule(c,day(base+3*86400),clock,count,'admin',0,base+3*86400)
    c.execute('DELETE FROM energy_intervals')
    c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',base+7*3600,base+19*3600,80))
    return base,cfg,schedule


def snapshot(c):
    return {t:[tuple(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY rowid')]
            for t in ('production_hours','production_audit','production_record_items','production_shift_schedules',
                      'production_shift_entries','production_entry_items','production_entry_audit','settings','energy_intervals')}


def test_two_legacy_inputs_one_shift_energy_once_readonly(client):
    with db.connect() as c:
        base,cfg,s=setup(c);before=snapshot(c)
        c.execute('PRAGMA query_only=ON')
        report=shifts.report(c,day(base),cfg,include_legacy=False)
        assert len(report['rows'])==1
        r=report['rows'][0]
        assert r['historical'] and r['kind']=='shift' and r['schedule_id'] is None and not r['can_input']
        assert r['start']==base+7*3600 and r['end']==base+19*3600 and r['shift_number']==1
        assert r['kg']==200 and r['kwh']==80 and r['entry_count']==2 and r['rp_per_kg']==600
        assert len(r['source_records'])==2
        assert report['summary']['kg']==200 and report['summary']['kwh']==80 and report['summary']['reported_periods']==1
        assert snapshot(c)==before
        # The reader must not create input periods or change automatic Telegram selection.
        assert shifts.periods(c,day(base))==[]
        with pytest.raises(production.ProductionError):shifts.resolve(c,day(base),1,s['id'])


def test_overnight_start_date_boundary_and_range_no_duplicate(client):
    with db.connect() as c:
        base,cfg,s=setup(c,hours=(6,7,18,19,23,24,30,31),grams=(1000,2000,3000,4000,5000,6000,7000,8000))
        previous=shifts.report(c,day(base-86400),cfg,include_legacy=False)
        report=shifts.report(c,day(base),cfg,include_legacy=False)
        following=shifts.report(c,day(base+86400),cfg,include_legacy=False)
        assert previous['rows'][0]['shift_number']==2 and previous['summary']['kg']==1
        assert [r['kg'] for r in report['rows']]==[5,22]
        assert following['summary']['kg']==8
        combined=shifts.report(c,day(base-86400),cfg,days=3,include_legacy=False)
        assert combined['summary']['kg']==36 and len(combined['rows'])==4
        refs=[ref for r in combined['rows'] for ref in r.get('source_records',[])]
        assert len(refs)==len(set(refs))==8


def test_cancel_correct_zero_and_original_audit(client):
    with db.connect() as c:
        base,cfg,s=setup(c)
        production_items.cancel(c,base+8*3600,1,'Input salah','web:admin')
        report=shifts.report(c,day(base),cfg,include_legacy=False)
        assert report['rows'][0]['kg']==100 and report['rows'][0]['entry_count']==1
        production.save_record(c,base+11*3600,0,'web:admin','web','Koreksi timbangan',1)
        report=shifts.report(c,day(base),cfg,include_legacy=False)
        assert report['rows'][0]['kg']==0 and report['rows'][0]['kg_per_kwh']==0
        production_items.cancel(c,base+11*3600,2,'Input salah','web:admin')
        before=snapshot(c)
        r=shifts.report(c,day(base),cfg,include_legacy=False)
        assert r['rows'][0]['kg'] is None and r['rows'][0]['status']=='cancelled'
        assert r['summary']['reported_periods']==0 and r['summary']['cancelled_periods']==1
        assert snapshot(c)==before


def test_partial_and_ongoing_do_not_hide_kg(client):
    with db.connect() as c:
        base,cfg,s=setup(c)
        c.execute('DELETE FROM energy_intervals')
        for ongoing in (False,True):
            now=base+(13 if ongoing else 24)*3600
            r=shifts.report(c,day(base),cfg,now=now,include_legacy=False)['rows'][0]
            assert r['kg']==200 and not r['complete'] and r['rp_per_kg'] is None
            assert r['finished'] is (not ongoing)
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',base+7*3600,base+13*3600,40))
        r=shifts.report(c,day(base),cfg,include_legacy=False)['rows'][0]
        assert r['kwh']==40 and r['kg']==200 and r['cost'] is None and r['rp_per_kg'] is None


def test_new_shift_projection_and_hourly_auto_unchanged(client):
    from app import production_entries as entries
    with db.connect() as c:
        base,cfg,s=setup(c)
        p=shifts.resolve(c,day(base+3*86400),1,s['id'],base+4*86400)
        entries.create(c,p,300000,'web:admin','web','fixture-new-shift',operator_id=1,now=base+4*86400)
        r=shifts.report(c,day(base),cfg,days=4,now=base+4*86400,include_legacy=False)
        assert r['summary']['kg']==500
        assert len([v for v in r['rows'] if v.get('historical')])==1
        current=next(v for v in r['rows'] if v['start']==p['start'])
        assert current['kg']==300 and current['can_input'] and current['schedule_id']==s['id']
        assert not current.get('historical')
        auto=shifts.report(c,day(base),cfg,include_legacy=True)
        assert auto['summary']['kg']==200 and all(v['kind']=='hourly' for v in auto['rows'])


@pytest.mark.parametrize('clock,count',[('06:30',2),('07:00',3)])
def test_unapproved_pattern_does_not_reinterpret_legacy(client,clock,count):
    with db.connect() as c:
        base,cfg,s=setup(c,clock=clock,count=count)
        assert shifts.report(c,day(base),cfg,include_legacy=False)['rows']==[]


def test_items_and_snapshot_names_aggregated_without_changing_sources(client):
    with db.connect() as c:
        base,cfg,s=setup(c)
        item=production_items.save_catalog(c,'Original item',True)
        for hour in (8,11):
            production.save_record(c,base+hour*3600,100000,'web:admin','web','Tambah rincian',1,items=[{'item_id':item['id'],'kg':'100'}])
        production_items.save_catalog(c,'New name',True,item['id'])
        before=snapshot(c)
        r=shifts.report(c,day(base),cfg,include_legacy=False)['rows'][0]
        assert r['items']==[{'item_id':item['id'],'item_name':'Original item','grams':200000}]
        assert r['reported_by']=='telegram:123 (Fixture)'
        assert snapshot(c)==before


def test_api_export_viewer_and_historical_writer_rejected(client):
    with db.connect() as c:base,cfg,s=setup(c)
    headers=login(client,'viewer')
    r=client.get(f'/shelly/api/production/report?day={day(base)}&view=shift')
    assert r.status_code==200 and r.json()['summary']['kg']==200
    csv_rows=list(csv.DictReader(io.StringIO(client.get(f'/shelly/api/production/export?day={day(base)}&view=shift').text.lstrip('\ufeff'))))
    assert len(csv_rows)==1 and csv_rows[0]['jenis_periode']=='shift'
    assert csv_rows[0]['rekap_historis']=='True' and csv_rows[0]['jadwal_id']==''
    assert float(csv_rows[0]['produk_jadi_kg'])==200 and float(csv_rows[0]['kWh_pabrik_tercatat'])==80
    assert csv_rows[0]['sumber_input'].count('legacy:')==2
    headers=login(client)
    body={'day':day(base),'shift_number':1,'schedule_id':s['id'],'kg':'200','operator_id':1,'request_key':'no-historical-write'}
    assert client.post('/shelly/api/production/shifts/entries',headers=headers,json=body).status_code==409
    assert client.get('/shelly/api/production/history').json()['total']==2


def test_mixed_meter_keeps_kg_but_never_invents_energy(client):
    with db.connect() as c:
        base,cfg,s=setup(c)
        c.execute("UPDATE production_hours SET device='other-meter' WHERE start=?",(base+11*3600,))
        r=shifts.report(c,day(base),cfg,include_legacy=False)
        assert r['rows'][0]['kg']==200 and r['rows'][0]['kwh'] is None
        assert r['rows'][0]['energy_issue']=='mixed_meters'
        assert r['summary']['kwh'] is None and r['summary']['rp_per_kg'] is None


def test_crossing_shift_boundary_is_not_split_silently(client):
    with db.connect() as c:
        base,cfg,s=setup(c,hours=(18,),grams=(100000,))
        c.execute('UPDATE production_hours SET period_end=? WHERE start=?',(base+20*3600,base+18*3600))
        r=shifts.report(c,day(base),cfg,include_legacy=False)
        assert r['rows']==[] and r['historical_unmapped_inputs']==1


def test_first_active_boundary_and_future_schedule_do_not_move_history(client, monkeypatch):
    # This fixture reaches today's 06:00–07:00; do not depend on wall-clock hour.
    monkeypatch.setattr(production.time, 'time', lambda: yesterday_start()+86400+8*3600)
    with db.connect() as c:
        base,cfg,s=setup(c,hours=(72,78),grams=(100000,200000))
        # Both inputs finish by07:00 on the activation day, so they belong to
        # yesterday's night shift, not the activation day's report.
        previous=shifts.report(c,day(base+2*86400),cfg,include_legacy=False)
        assert previous['rows'][0]['kg']==300 and previous['rows'][0]['shift_number']==2
        active=shifts.report(c,day(base+3*86400),cfg,include_legacy=False)
        assert all(not r.get('historical') for r in active['rows'])
        original=snapshot(c)
        shifts.create_schedule(c,day(base+6*86400),'07:00',3,'admin',s['id'],base+3*86400)
        unchanged=shifts.report(c,day(base+2*86400),cfg,include_legacy=False)
        assert unchanged['rows']==previous['rows']
        assert shifts.periods(c,day(base+2*86400))==[]
        assert original['production_hours']==snapshot(c)['production_hours']


def test_historical_tou_counts_full_shift_bands_once(client):
    with db.connect() as c:
        base,cfg,s=setup(c)
        cfg=cfg|{'tariff_mode':'tou','tariff_lwbp':1000,'tariff_wbp':2000,'wbp_start':'18:00','wbp_end':'22:00'}
        c.execute('DELETE FROM energy_intervals')
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',base+7*3600,base+19*3600,120))
        r=shifts.report(c,day(base),cfg,include_legacy=False)['rows'][0]
        assert r['lwbp_kwh']==110 and r['wbp_kwh']==10 and r['cost']==130000
        assert r['kg']==200 and r['rp_per_kg']==650


def test_cancelled_different_meter_does_not_poison_active_energy(client):
    with db.connect() as c:
        base,cfg,s=setup(c)
        production_items.cancel(c,base+8*3600,1,'Salah laporan','web:admin')
        c.execute("UPDATE production_hours SET device='retired-meter' WHERE start=?",(base+8*3600,))
        r=shifts.report(c,day(base),cfg,include_legacy=False)['rows'][0]
        assert r['kg']==100 and r['kwh']==80 and r['complete'] and r['energy_issue'] is None


def test_historical_csv_neutralizes_formula_names(client):
    with db.connect() as c:
        base,cfg,s=setup(c)
        c.execute("UPDATE production_hours SET operator_name='=SUM(1,2)',reported_by='@unsafe'")
    login(client,'viewer')
    rows=list(csv.DictReader(io.StringIO(client.get(f'/shelly/api/production/export?day={day(base)}&view=shift').text.lstrip('\ufeff'))))
    assert rows[0]['nama_operator']=="'=SUM(1,2)" and rows[0]['pelapor_awal']=="'@unsafe"
