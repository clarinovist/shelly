import json
from datetime import datetime

import pytest

from app import db, production_shifts as shifts, telegram_production as bot
from app.energy import TZ
from test_app import client
from test_production import setup_bot, update, yesterday_start
from test_telegram_quick import session, reply, callback


def setup(c):
    start=yesterday_start()+7*3600
    day=datetime.fromtimestamp(start,TZ).date().isoformat()
    setup_bot(c,start)
    s=shifts.create_schedule(c,day,'07:00',2,'admin',0,start)
    now=start+43200+300
    bot.process_update(c,'bot',update(1,'/produksi',now),now)
    return start,day,s,now


def test_quick_shift_receipt_midnight_dedup_no_metrics(client):
    with db.connect() as c:
        start,day,s,now=setup(c)
        now=start+86400-300
        # Refresh the draft just before the overnight shift ends; confirm afterwards.
        bot.process_update(c,'bot',update(3,'/produksi',now),now)
        bot.process_update(c,'bot',update(5,'1000,5',now),now+5)
        stage,data,expires=session(c)
        assert stage=='confirm' and data['shift_number']==2 and data['start']==start+43200
        assert data['end']==start+86400 and data['day']==day
        text=reply(c)['text']
        assert 'Shift 2' in text and day in text and datetime.fromtimestamp(data['end'],TZ).date().isoformat() in text
        for banned in ('kWh','Rp','cakupan','tarif','produktivitas'):assert banned not in text
        bot.process_update(c,'bot',callback(6,data['nonce']),now+310)
        bot.process_update(c,'bot',callback(7,data['nonce']),now+311)
        row=c.execute('SELECT * FROM production_shift_entries').fetchone()
        assert row['grams']==1000500 and row['period_end']==start+86400
        assert c.execute('SELECT COUNT(*) FROM production_entry_audit').fetchone()[0]==1
        texts=[json.loads(r[0]).get('body',{}).get('text','') for r in c.execute('SELECT payload FROM telegram_outbox')]
        assert any('Tersimpan' in t and 'Shift 2' in t for t in texts)
        assert all('kWh' not in t and 'Rp/kg' not in t for t in texts)


def test_manual_shift_buttons_preserve_zero_nonce_and_resume(client):
    with db.connect() as c:
        start,day,s,now=setup(c)
        bot.process_update(c,'bot',update(3,'0',now),now)
        old=session(c)[1]['nonce']
        bot.process_update(c,'bot',callback(4,old,'period'),now)
        bot.process_update(c,'bot',update(5,day,now),now)
        stage,data,expires=session(c)
        assert stage=='shift' and data['grams']==0
        buttons=reply(c)['reply_markup']['inline_keyboard']
        choice=next(b['callback_data'] for row in buttons for b in row if b['callback_data'].startswith('shift:'))
        assert len(choice.encode())<=64
        bot.process_update(c,'bot',callback(6,'resume','nav'),now)
        assert session(c)==(stage,data,expires)
        forged=callback(7,'bad:1:1','shift')
        bot.process_update(c,'bot',forged,now)
        assert session(c)==(stage,data,expires)
        cb=callback(8,'unused');cb['callback_query']['data']=choice
        bot.process_update(c,'bot',cb,now)
        assert session(c)[0]=='confirm' and session(c)[1]['grams']==0
        assert session(c)[1]['nonce']!=old
        bot.process_update(c,'bot',callback(9,old),now)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==0
        bot.process_update(c,'bot',callback(10,session(c)[1]['nonce']),now)
        assert c.execute('SELECT grams FROM production_shift_entries').fetchone()[0]==0


def test_first_shift_running_accepts_addition_no_hourly_fallback(client):
    with db.connect() as c:
        start,day,s,now=setup(c)
        now=start+3600
        bot.process_update(c,'bot',update(3,'100',now),now)
        assert session(c)[0]=='confirm'
        assert 'sementara' in reply(c)['text']
        data=session(c)[1]
        assert data['start']==start
        bot.process_update(c,'bot',callback(4,data['nonce']),now+1)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert c.execute('SELECT grams FROM production_shift_entries').fetchone()[0]==100000


def test_old_hourly_draft_cannot_save_after_schedule_activation(client):
    start=yesterday_start()+7*3600
    day=datetime.fromtimestamp(start,TZ).date().isoformat()
    with db.connect() as c:
        setup_bot(c,start)
        now=start+3900
        bot.process_update(c,'bot',update(1,'/produksi',now),now)
        bot.process_update(c,'bot',update(3,'10',now),now)
        data=session(c)[1]
        shifts.create_schedule(c,day,'07:00',2,'admin',0,now)
        bot.process_update(c,'bot',callback(4,data['nonce']),now)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert 'shift' in reply(c)['text']


@pytest.mark.parametrize('mutate', ['revoke','worker','meter'])
def test_shift_confirmation_rechecks_permission_worker_meter(client,mutate):
    with db.connect() as c:
        start,day,s,now=setup(c)
        bot.process_update(c,'bot',update(3,'100',now),now)
        data=session(c)[1]
        if mutate=='revoke':c.execute('UPDATE production_operators SET active=0')
        elif mutate=='worker':c.execute('UPDATE production_workers SET active=0')
        else:c.execute("UPDATE production_config SET device='missing'")
        bot.process_update(c,'bot',callback(4,data['nonce']),now)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==0


def test_transition_day_legacy_hour_available_before_first_shift_finishes(client):
    start=yesterday_start();day=datetime.fromtimestamp(start,TZ).date().isoformat();now=start+8*3600
    with db.connect() as c:
        setup_bot(c,start)
        shifts.create_schedule(c,day,'07:00',2,'admin',0,now)
        bot.process_update(c,'bot',update(1,'/periode',now),now)
        bot.process_update(c,'bot',update(3,day,now),now)
        assert session(c)[0]=='shift'
        button=next(b for row in reply(c)['reply_markup']['inline_keyboard'] for b in row if b['callback_data'].startswith('legacyhours:'))
        cb=callback(4,'unused');cb['callback_query']['data']=button['callback_data']
        bot.process_update(c,'bot',cb,now)
        assert session(c)[0]=='hour'
        bot.process_update(c,'bot',update(5,'05',now),now)
        bot.process_update(c,'bot',update(6,'123',now),now)
        data=session(c)[1]
        assert data['start']==start+5*3600 and 'schedule_id' not in data
        bot.process_update(c,'bot',callback(7,data['nonce']),now)
        record=c.execute('SELECT * FROM production_hours').fetchone()
        assert record['grams']==123000 and record['schedule_id'] is None
