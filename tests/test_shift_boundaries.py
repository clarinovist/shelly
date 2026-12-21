import json
from datetime import datetime

import pytest

from app import db, production, production_shifts as shifts, telegram_production as bot
from app.energy import TZ
from test_app import client
from test_production import seed, setup_bot, update, yesterday_start
from test_production_shifts import stamp
from test_telegram_quick import session, reply, callback


@pytest.mark.parametrize('count,clock',[(2,'20:30'),(3,'23:45'),(3,'07:15'),(2,'00:00')])
def test_calendar_start_dates_partition_contiguous_shift_timeline(client,count,clock):
    with db.connect() as c:
        now=stamp('2026-09-17T00:00')
        s=shifts.create_schedule(c,'2026-09-17',clock,count,'admin',0,now)
        rows=[p for day in ('2026-09-17','2026-09-18','2026-09-19') for p in shifts.periods(c,day)]
        assert rows[0]['start']==s['effective_start']
        for p in rows:
            assert p['day']==datetime.fromtimestamp(p['start'],TZ).date().isoformat()
            assert p['end']-p['start']==86400//count
        assert all(a['end']==b['start'] for a,b in zip(rows,rows[1:]))
        sent=stamp('2026-09-19T00:00')
        p=shifts.previous_completed(c,sent)
        assert p['end']<=sent and p['start']>=s['effective_start']


def test_transition_same_day_distinct_schedule_identity_no_gap(client):
    with db.connect() as c:
        now=stamp('2026-09-17T00:00')
        a=shifts.create_schedule(c,'2026-09-17','07:00',2,'admin',0,now)
        b=shifts.create_schedule(c,'2026-09-18','19:00',3,'admin',a['id'],now)
        rows=shifts.periods(c,'2026-09-18')
        assert [p['start'] for p in rows]==[stamp('2026-09-18T07:00'),stamp('2026-09-18T19:00')]
        assert rows[0]['end']==rows[1]['start']
        assert rows[0]['shift_number']==rows[1]['shift_number']==1
        assert shifts.resolve(c,'2026-09-18',1,b['id'],stamp('2026-09-19T03:00'))==rows[1]


def test_shift_tou_zero_and_missing_weighted_coverage(client):
    start=yesterday_start()+7*3600
    day=datetime.fromtimestamp(start,TZ).date().isoformat()
    with db.connect() as c:
        cfg=seed(c,start)|{'tariff_mode':'tou','tariff_lwbp':1000,'tariff_wbp':2000,'wbp_start':'18:00','wbp_end':'22:00'}
        s=shifts.create_schedule(c,day,'07:00',2,'admin',0,start)
        c.execute('DELETE FROM energy_intervals')
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',start,start+86400,240))
        p1=shifts.resolve(c,day,1,s['id'],start+86400);p2=shifts.resolve(c,day,2,s['id'],start+86400)
        shifts.save(c,p1,100000,'a','web',operator_id=1,now=start+86400)
        data=shifts.report(c,day,cfg,now=start+86400)
        first=next(r for r in data['rows'] if r['shift_number']==1)
        assert first['lwbp_kwh']==110 and first['wbp_kwh']==10
        assert data['summary']['missing_periods']==8 and data['summary']['rp_per_kg']==1300
        shifts.save(c,p2,0,'a','web',operator_id=1,now=start+86400)
        data=shifts.report(c,day,cfg,now=start+86400)
        assert data['summary']['kwh']==240 and data['summary']['rp_per_kg']==2800
        second=next(r for r in data['rows'] if r['shift_number']==2)
        assert second['kg_per_kwh']==0 and second['rp_per_kg'] is None
        c.execute('DELETE FROM energy_intervals')
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',start,start+43200,120))
        data=shifts.report(c,day,cfg,now=start+86400)
        assert data['summary']['rp_per_kg'] is None and data['summary']['kg']==100


def test_migration_from_true_pre_shift_schema_preserves_records_audit_settings(client):
    start=yesterday_start()
    with db.connect() as c:
        seed(c,start)
        production.save_record(c,start,1000,'original','web',operator_id=1)
        production.save_record(c,start,2000,'editor','web','Koreksi awal',1)
        audit=[tuple(r) for r in c.execute('SELECT * FROM production_audit')]
        config=c.execute('SELECT value FROM settings').fetchone()[0]
        c.execute('PRAGMA foreign_keys=OFF')
        # SQLite recreate a pre-shift table, as on deployed release.
        c.execute('ALTER TABLE production_hours RENAME TO temporary_hours')
        c.execute('CREATE TABLE production_hours (start INTEGER PRIMARY KEY,device TEXT,grams INTEGER,version INTEGER,actor TEXT,source TEXT,updated REAL,operator_id INTEGER,operator_name TEXT,reported_by TEXT)')
        c.execute('INSERT INTO production_hours SELECT start,device,grams,version,actor,source,updated,operator_id,operator_name,reported_by FROM temporary_hours')
        c.execute('DROP TABLE temporary_hours')
        before=tuple(c.execute('SELECT * FROM production_hours').fetchone())
    db.initialize();db.initialize()
    with db.connect() as c:
        row=c.execute('SELECT * FROM production_hours').fetchone()
        assert tuple(row)[:10]==before and row['period_end']==start+3600 and row['schedule_id'] is None
        assert [tuple(r) for r in c.execute('SELECT * FROM production_audit')]==audit
        assert c.execute('SELECT value FROM settings').fetchone()[0]==config
        assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'


def test_old_end_snapshot_rechecked_after_future_schedule_transition(client):
    start=yesterday_start()+7*3600;day=datetime.fromtimestamp(start,TZ).date().isoformat()
    with db.connect() as c:
        seed(c,start)
        s=shifts.create_schedule(c,day,'07:00',2,'a',0,start)
        p=shifts.resolve(c,day,1,s['id'],start+43200)
        with pytest.raises(production.ProductionError):
            shifts.save(c,p|{'end':p['end']+1},1000,'a','web',operator_id=1,now=start+43200)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0


def test_manual_8h_full_flow_and_duplicate_shift(client):
    start=yesterday_start()+7*3600;day=datetime.fromtimestamp(start,TZ).date().isoformat();now=start+86400
    with db.connect() as c:
        setup_bot(c,start);shifts.create_schedule(c,day,'07:00',3,'admin',0,start)
        bot.process_update(c,'bot',update(1,'/periode',now),now)
        bot.process_update(c,'bot',update(3,day,now),now)
        data=session(c)[1];assert len(data['shift_options'])==3
        action=f'shift:{data["nonce"]}:{data["shift_options"][0]["schedule_id"]}:3'
        cb=callback(4,'unused');cb['callback_query']['data']=action;bot.process_update(c,'bot',cb,now)
        assert session(c)[0]=='kg' and session(c)[1]['end']==start+86400
        assert 'shift terpilih' in reply(c)['text'] and 'Periode otomatis' not in reply(c)['text']
        saved_session=session(c)
        bot.process_update(c,'bot',callback(5,'resume','nav'),now)
        assert session(c)==saved_session and 'shift terpilih' in reply(c)['text']
        bot.process_update(c,'bot',update(6,'125.125',now),now)
        data=session(c)[1];bot.process_update(c,'bot',callback(7,data['nonce']),now)
        assert c.execute('SELECT grams FROM production_shift_entries').fetchone()[0]==125125
        # At the exact boundary, quick input proposes the new current shift.
        bot.process_update(c,'bot',update(8,'/produksi',now),now)
        bot.process_update(c,'bot',update(10,'20',now),now)
        assert 'tambahan' in reply(c)['text'].lower()
        assert session(c)[1]['start']==now and session(c)[1]['shift_number']==1
        assert any(b['callback_data'].startswith('prod:') for row in reply(c)['reply_markup']['inline_keyboard'] for b in row)
        bot.process_update(c,'bot',callback(11,session(c)[1]['nonce']),now)
        assert c.execute('SELECT SUM(grams) FROM production_shift_entries').fetchone()[0]==145125
