"""Shift scheduling and accounting, isolated SQLite only."""
from datetime import datetime

import pytest

from app import db, production
from app.energy import TZ
from test_app import client, login
from test_production import seed, yesterday_start


def modules():
    from app import production_shifts as shifts
    return shifts


def stamp(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=TZ).timestamp())


def test_schedule_midnight_minutes_and_automatic_period(client):
    shifts = modules()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        now = stamp('2026-09-17T07:00')
        s = shifts.create_schedule(c, '2026-09-17', '06:30', 2, 'admin', 0, now)
        rows = shifts.periods(c, '2026-09-17')
        assert [(p['start'], p['end']) for p in rows] == [
            (stamp('2026-09-17T06:30'), stamp('2026-09-17T18:30')),
            (stamp('2026-09-17T18:30'), stamp('2026-09-18T06:30'))]
        p = shifts.previous_completed(c, stamp('2026-09-18T06:35'))
        assert p['day'] == '2026-09-17' and p['shift_number'] == 2 and p['schedule_id'] == s['id']
        assert shifts.previous_completed(c, stamp('2026-09-17T18:30'))['shift_number'] == 1
        with pytest.raises(production.ProductionError, match='selesai'):
            shifts.previous_completed(c, now)


def test_schedule_transition_boundary_revision_and_history(client):
    shifts = modules()
    now = stamp('2026-09-17T07:00')
    with db.connect() as c:
        a = shifts.create_schedule(c, '2026-09-17', '07:00', 3, 'admin', 0, now)
        before = shifts.periods(c, '2026-09-17')
        with pytest.raises(production.ProductionError, match='batas'):
            shifts.create_schedule(c, '2026-09-18', '08:00', 2, 'admin', a['id'], now)
        with pytest.raises(production.ProductionError, match='berubah'):
            shifts.create_schedule(c, '2026-09-18', '07:00', 2, 'admin', 0, now)
        b = shifts.create_schedule(c, '2026-09-18', '07:00', 2, 'admin', a['id'], now)
        assert shifts.periods(c, '2026-09-17') == before
        assert len(shifts.periods(c, '2026-09-18')) == 2
        assert shifts.previous_completed(c, b['effective_start'])['schedule_id'] == a['id']
        with pytest.raises(production.ProductionError):
            shifts.create_schedule(c, '2026-09-17', '15:00', 2, 'admin', b['id'], now)


@pytest.mark.parametrize('clock,count', [('24:00',2),('7:00',2),('06:60',2),('07:00',4),('07:00',True)])
def test_schedule_invalid_inputs(client, clock, count):
    with db.connect() as c, pytest.raises(production.ProductionError):
        modules().create_schedule(c, '2026-09-17', clock, count, 'admin', 0, stamp('2026-09-17T00:00'))


def test_shift_save_metrics_correction_audit_and_hourly_guard(client):
    shifts = modules()
    start = yesterday_start() + 7*3600
    day = datetime.fromtimestamp(start,TZ).date().isoformat()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        cfg=seed(c,start)
        s=shifts.create_schedule(c,day,'07:00',2,'admin',0,start)
        # One complete 12-hour cumulative interval; boundary allocation is explicit.
        c.execute('DELETE FROM energy_intervals')
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',start,start+43200,120))
        p=shifts.resolve(c,day,1,s['id'],start+43200)
        row=shifts.save(c,p,1000000,'test','web',operator_id=1,now=start+43200)
        assert row['period_end']==start+43200 and row['shift_number']==1
        with pytest.raises(production.ProductionError):shifts.save(c,p,1000,'test','web',operator_id=1,now=start+43200)
        with pytest.raises(production.ProductionError):production.save_record(c,start+3600,1000,'test','web',operator_id=1,now=start+43200)
        result=shifts.report(c,day,cfg,now=start+86400)
        assert result['summary']['reported_periods']==1 and result['summary']['missing_periods']==8  # seven pre-activation hours + one shift
        assert result['summary']['rp_per_kg']==180 and result['summary']['kwh_per_kg']==.12
        shift_row=next(r for r in result['rows'] if r['shift_number']==1)
        assert shift_row['end']-shift_row['start']==43200
        corrected=shifts.save(c,p,800000,'admin','web',expected_version=1,reason='Koreksi timbangan',now=start+86400)
        assert corrected['reported_by']=='test' and corrected['version']==2
        assert c.execute('SELECT COUNT(*) FROM production_audit').fetchone()[0]==2
        c.execute('DELETE FROM energy_intervals')
        result=shifts.report(c,day,cfg,now=start+86400)
        assert result['summary']['rp_per_kg'] is None


def test_activation_preserves_hourly_report_and_rejects_overlap(client):
    shifts=modules(); start=yesterday_start()+7*3600
    day=datetime.fromtimestamp(start,TZ).date().isoformat()
    with db.connect() as c:
        cfg=seed(c,start)
        old=production.save_record(c,start,1000,'old','web',operator_id=1,now=start+3600)
        with pytest.raises(production.ProductionError,match='laporan'):
            shifts.create_schedule(c,day,'07:00',2,'admin',0,start+3600)
        shifts.create_schedule(c,day,'08:00',2,'admin',0,start+3600)
        assert dict(c.execute('SELECT * FROM production_hours').fetchone())==old
        revised=production.save_record(c,start,2000,'admin','web','Koreksi lama',1,now=start+7200)
        assert revised['period_end']==start+3600 and revised['schedule_id'] is None
        data=shifts.report(c,day,cfg,now=start+86400)
        assert any(r['start']==start and r['kg']==2 for r in data['rows'])
        assert data['summary']['kg']==2


def test_migration_idempotency_no_default_schedule(client):
    with db.connect() as c:
        seed(c,yesterday_start())
        production.save_record(c,yesterday_start(),1000,'old','web',operator_id=1)
        original=[tuple(r) for r in c.execute('SELECT * FROM production_hours')]
    db.initialize(); db.initialize()
    with db.connect() as c:
        assert [tuple(r) for r in c.execute('SELECT * FROM production_hours')]==original
        assert c.execute('SELECT COUNT(*) FROM production_shift_schedules').fetchone()[0]==0


def test_schedule_api_admin_viewer_csrf_and_shift_save(client):
    shifts=modules(); start=yesterday_start()+7*3600
    day=datetime.fromtimestamp(start,TZ).date().isoformat()
    with db.connect() as c:seed(c,start)
    headers=login(client,'viewer')
    body={'day':day,'start_time':'07:00','shift_count':2,'expected_revision':0}
    assert client.get('/shelly/api/production/shifts/schedules').status_code==200
    assert client.post('/shelly/api/production/shifts/schedules',json=body,headers=headers).status_code==403
    headers=login(client)
    assert client.post('/shelly/api/production/shifts/schedules',json=body).status_code==403
    r=client.post('/shelly/api/production/shifts/schedules',json=body,headers=headers)
    assert r.status_code==200,r.text
    s=r.json()
    r=client.post('/shelly/api/production/shifts/records',json={'day':day,'shift_number':1,'schedule_id':s['id'],'kg':'1000','operator_id':1},headers=headers)
    assert r.status_code==200,r.text
    data=client.get('/shelly/api/production/report?day='+day).json()
    assert data['mode']=='shift' and data['summary']['kg']==1000
    assert 'jam_selesai_WIB' in client.get('/shelly/api/production/export?day='+day).text
