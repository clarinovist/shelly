"""Telegram items/history: disposable DB, no network or real identity mutations."""
import json
from datetime import datetime

import pytest

from app import db, production, production_items, production_entries as entries, production_shifts as shifts, telegram_production as bot
from app.energy import TZ
from test_app import client
from test_production import setup_bot, update, yesterday_start
from test_telegram_quick import session, reply, callback


class Chat:
    def __init__(self, c, now, user='123'):
        self.c, self.now, self.user, self.uid = c, now, user, 0

    def text(self, value, advance=1):
        self.now += advance; self.uid += 1
        bot.process_update(self.c,'bot',update(self.uid,value,self.now,user=self.user),self.now)
        return reply(self.c)

    def tap(self, action, advance=1):
        self.now += advance; self.uid += 1
        cb=callback(self.uid,'unused',user=int(self.user));cb['callback_query']['data']=action
        bot.process_update(self.c,'bot',cb,self.now)
        return reply(self.c)

    def button(self, prefix, advance=1):
        markup=reply(self.c)['reply_markup']['inline_keyboard']
        action=next(b['callback_data'] for row in markup for b in row if b.get('callback_data','').startswith(prefix))
        return self.tap(action,advance)


def setup(c,count=2,shift=True):
    start=yesterday_start()+7*3600
    setup_bot(c,start)
    if shift:
        shifts.create_schedule(c,datetime.fromtimestamp(start,TZ).date().isoformat(),'07:00',2,'fixture',0,start)
    catalog=[production_items.save_catalog(c,f'Item {i+1:02}',True) for i in range(count)]
    return Chat(c,start+43200+300),catalog,start


def begin(chat):
    chat.text('/produksi')
    assert session(chat.c)[1]['operator_id'] == 1


def add(chat,item_index,kg):
    d=session(chat.c)[1]
    chat.tap(f'item:{d["nonce"]}:{item_index}')
    chat.text(kg)


def test_two_items_one_shift_atomic_receipt_and_dedup(client):
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat)
        assert session(c)[0]=='item_pick'
        add(chat,items[0]['id'],'800,125')
        first=dict(session(c)[1]);assert first['start']==start+43200
        chat.button('itadd:');add(chat,items[1]['id'],'450')
        data=session(c)[1]
        assert data['start']==first['start'] and data['first_kg_at']==first['first_kg_at']
        assert data['grams']==1250125 and len(data['items'])==2
        chat.button('itdone:');nonce=session(c)[1]['nonce']
        text=reply(c)['text'];assert 'Item 01' in text and 'Item 02' in text and '1250,125' in text
        chat.tap('prod:'+nonce);chat.tap('prod:'+nonce)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==1
        assert c.execute('SELECT COUNT(*) FROM production_entry_audit').fetchone()[0]==1
        record=c.execute('SELECT * FROM production_shift_entries').fetchone()
        assert record['grams']==1250125 and record['operator_id']==1 and record['reported_by']=='telegram:123 (Operator)'
        assert entries.lines(c,record['id'])==data['items']
        texts=[json.loads(r[0]).get('body',{}).get('text','') for r in c.execute('SELECT payload FROM telegram_outbox')]
        assert any('Tersimpan' in t and 'Item 01' in t and 'Item 02' in t for t in texts)
        assert all('kWh' not in t and 'Rp/kg' not in t and 'cakupan' not in t for t in texts)


def test_late_second_item_keeps_firstkg_period_across_hour_boundary(client):
    with db.connect() as c:
        chat,items,start=setup(c,shift=False);chat.now=start+3590;begin(chat)
        add(chat,items[0]['id'],'1')
        first=session(c)[1].copy()
        chat.button('itadd:',advance=20);add(chat,items[1]['id'],'2')
        data=session(c)[1]
        assert data['start']==first['start'] and data['first_kg_at']==first['first_kg_at']
        assert data['start']==start-3600


def test_edit_remove_zero_and_stale_buttons(client):
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat);add(chat,items[0]['id'],'0')
        old=session(c)[1]['nonce']
        chat.button('itadd:');add(chat,items[1]['id'],'2')
        before=session(c)
        chat.tap(f'itdrop:{old}:{items[0]["id"]}')
        assert session(c)==before
        chat.tap('nav:resume')
        chat.button('itedit:');chat.text('3,125')
        assert session(c)[1]['grams']==5125
        chat.button('itdrop:')
        assert len(session(c)[1]['items'])==1 and session(c)[1]['grams']==2000
        chat.button('itdone:');chat.tap('prod:'+session(c)[1]['nonce'])
        assert c.execute('SELECT grams FROM production_shift_entries').fetchone()[0]==2000


@pytest.mark.parametrize('bad',['-1','1e3','1000001','0.0001','1,000.5'])
def test_badkg_does_not_lock_period_or_change_items(client,bad):
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat);chat.button('item:')
        original=session(c)[1].copy();chat.text(bad)
        assert session(c)[0]=='item_kg' and session(c)[1]==original
        assert 'start' not in session(c)[1]


def test_empty_catalog_remains_scalar_allinactive_never_scalar(client):
    with db.connect() as c:
        chat,items,start=setup(c,count=0);begin(chat)
        assert session(c)[0]=='quick_kg'
        chat.text('/batal')
        item=production_items.save_catalog(c,'Retired',False)
        begin(chat)
        assert session(c)[0]=='item_pick'
        assert 'aktif' in reply(c)['text']
        chat.text('10')
        assert session(c)[0]=='item_pick' and 'grams' not in session(c)[1]


def test_old_scalar_draft_cannot_save_after_catalog_enabled(client):
    with db.connect() as c:
        chat,_,start=setup(c,count=0);begin(chat);chat.text('10')
        nonce=session(c)[1]['nonce'];production_items.save_catalog(c,'New',True)
        chat.tap('prod:'+nonce)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==0
        assert '/batal' in reply(c)['text']


@pytest.mark.parametrize('change',['rename','inactive','worker','reporter'])
def test_confirm_revalidates_items_and_access(client,change):
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat);add(chat,items[0]['id'],'1');chat.button('itdone:')
        nonce=session(c)[1]['nonce']
        if change=='rename':production_items.save_catalog(c,'Changed',True,items[0]['id'])
        elif change=='inactive':production_items.save_catalog(c,items[0]['name'],False,items[0]['id'])
        elif change=='worker':c.execute('UPDATE production_workers SET active=0')
        else:c.execute('UPDATE production_operators SET active=0')
        chat.tap('prod:'+nonce)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==0


def test_manual_period_change_retains_all_lines_and_total_zero(client):
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat);add(chat,items[0]['id'],'0');chat.button('itdone:')
        chat.button('period:');chat.text(datetime.fromtimestamp(start,TZ).date().isoformat());chat.button('shift:')
        assert session(c)[1]['items'][0]['grams']==0 and session(c)[1]['grams']==0
        chat.button('itdone:');chat.tap('prod:'+session(c)[1]['nonce'])
        assert c.execute('SELECT grams FROM production_shift_entries').fetchone()[0]==0


def test_own_history_retains_pending_draft_and_hides_other_accounts(client):
    with db.connect() as c:
        chat,_,start=setup(c,count=0)
        own=production.save_record(c,start-7200,1000,'telegram:123 (Original)','telegram',operator_id=1,now=chat.now)
        production.save_record(c,start-3600,999000,'telegram:1234 (Someone)','telegram',operator_id=1,now=chat.now)
        production_items.cancel(c,own['start'],1,'Salah timbang','web:admin',now=chat.now)
        begin(chat);before=session(c)
        chat.text('/laporan')
        assert session(c)==before
        text=reply(c)['text'];assert 'Dibatalkan' in text and 'Item belum tercatat' in text and '999' not in text
        assert all(term not in text for term in ('kWh','Rp/kg','tarif','cakupan'))
        assert 'Laporan saya' in text


def test_catalog_pagination_rejects_not_offered_and_old_page_nonce(client):
    with db.connect() as c:
        chat,items,start=setup(c,count=8);begin(chat)
        original=session(c);nonce=original[1]['nonce']
        chat.tap(f'item:{nonce}:{items[-1]["id"]}')
        assert session(c)==original
        chat.tap('nav:resume');chat.button('itnext:')
        second=session(c)
        chat.tap(f'item:{nonce}:{items[0]["id"]}')
        assert session(c)==second
        chat.tap('nav:resume');add(chat,items[-1]['id'],'1')
        assert session(c)[1]['items'][0]['item_id']==items[-1]['id']


def test_sum_limit_duplicate_item_and_twenty_lines_bounded(client):
    from app import telegram_chat_items as helper
    with db.connect() as c:
        chat,items,start=setup(c,count=21);begin(chat);add(chat,items[0]['id'],'1000000')
        chat.button('itadd:');nonce=session(c)[1]['nonce']
        original=session(c)
        chat.tap(f'item:{nonce}:{items[0]["id"]}')
        assert session(c)==original
        chat.tap('nav:resume');chat.button('item:');old=session(c)[1].copy();chat.text('0.001')
        assert session(c)[1]==old and 'maksimal' in reply(c)['text']
        data={**old,'items':[{'item_id':r['id'],'item_name':r['name'],'grams':1} for r in items[:20]]}
        helper.summary(data)
        text,markup=helper.view('item_summary',data)
        assert not any(b['callback_data'].startswith('itadd:') for row in markup['inline_keyboard'] for b in row)
        with pytest.raises(production.ProductionError):helper.handle(c,'item_summary',data,'itadd:'+data['nonce'],'',None,chat.now)
        assert len(text.encode('utf-16-le'))//2<4096
        assert all(len(b['callback_data'].encode())<=64 for row in markup['inline_keyboard'] for b in row)


def test_remove_last_item_keeps_first_period_and_requires_nonempty_confirm(client):
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat);add(chat,items[0]['id'],'1')
        initial=session(c)[1].copy();chat.button('itdrop:')
        empty=session(c)[1]
        assert empty['items']==[] and empty['start']==initial['start']
        chat.tap('itdone:'+empty['nonce'])
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==0
        chat.tap('nav:resume');chat.button('itadd:');add(chat,items[1]['id'],'2')
        assert session(c)[1]['first_kg_at']==initial['first_kg_at'] and session(c)[1]['start']==initial['start']


def test_multidraft_menus_and_history_never_change_expiry(client):
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat);add(chat,items[0]['id'],'1')
        original=session(c)
        for cmd in ('/laporan','/bantuan','/menu','/produksi'):
            chat.text(cmd);assert session(c)==original
        for action in ('nav:reports','nav:help','nav:menu','nav:input','nav:period','nav:resume'):
            chat.tap(action);assert session(c)==original


def test_expired_multi_confirm_and_group_callback_cannot_save(client):
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat);add(chat,items[0]['id'],'1');chat.button('itdone:')
        data=session(c)[1];original=session(c)
        chat.uid+=1;cb=callback(chat.uid,data['nonce']);cb['callback_query']['message']['chat']['type']='group'
        bot.process_update(c,'bot',cb,chat.now)
        assert session(c)==original
        chat.tap('prod:'+data['nonce'],advance=901)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==0


def test_manual_first_flow_accepts_items_and_keeps_selected_date(client):
    with db.connect() as c:
        chat,items,start=setup(c);chat.text('/periode')
        day=datetime.fromtimestamp(start,TZ).date().isoformat();chat.text(day);chat.button('shift:')
        assert session(c)[0]=='item_pick'
        add(chat,items[0]['id'],'1');assert not session(c)[1]['automatic']
        assert session(c)[1]['start']==start
        chat.button('itdone:');chat.tap('prod:'+session(c)[1]['nonce'])
        assert c.execute('SELECT grams FROM production_shift_entries').fetchone()[0]==1000


def test_delayed_poll_locks_kg_message_not_poll_or_confirmation(client):
    with db.connect() as c:
        chat,items,start=setup(c,shift=False);chat.now=start+3590;begin(chat);chat.button('item:')
        sent=chat.now+1;chat.uid+=1
        bot.process_update(c,'bot',update(chat.uid,'1',sent),sent+20)
        assert session(c)[1]['start']==start-3600
        assert session(c)[1]['first_kg_at']==sent


def test_history_pagination_own_reporter_signature_expiry_and_no_draft_mutation(client):
    with db.connect() as c:
        chat,_,start=setup(c,count=0)
        for i in range(3):production.save_record(c,start-(i+1)*3600,(i+1)*1000,'telegram:123 (Own)','telegram',operator_id=1,now=chat.now)
        begin(chat);original=session(c);chat.text('/laporan')
        assert '1 dari 3' in reply(c)['text']
        buttons=reply(c)['reply_markup']['inline_keyboard'];next_action=next(b['callback_data'] for row in buttons for b in row if b['text']=='Berikutnya')
        assert len(next_action.encode())<=64
        chat.tap(next_action);assert '2 dari 3' in reply(c)['text'] and session(c)==original
        chat.tap(next_action[:-1]+('0' if next_action[-1]!='0' else '1'));assert 'kedaluwarsa' in reply(c)['text']
        assert session(c)==original
        c.execute("INSERT INTO production_operators VALUES ('456','Other',1,0)")
        other=Chat(c,chat.now,'456');other.uid=chat.uid;other.tap(next_action)
        assert 'kedaluwarsa' in reply(c)['text'] and 'Total produk' not in reply(c)['text']
        chat.uid=other.uid;chat.tap(next_action,advance=901)
        assert 'kedaluwarsa' in reply(c)['text']


@pytest.mark.parametrize('role',['owner','revoked','unregistered'])
def test_history_not_available_to_nonreporter_roles(client,role):
    with db.connect() as c:
        chat,_,start=setup(c,count=0)
        production.save_record(c,start-3600,123000,'telegram:123 (Own)','telegram',operator_id=1,now=chat.now)
        if role=='owner':
            c.execute("INSERT INTO telegram_owners(name,username,telegram_id,active,verified_bot,confirmed,updated) VALUES ('Owner','','123',1,'bot',1,1)")
        elif role=='revoked':c.execute('UPDATE production_operators SET active=0')
        else:c.execute('DELETE FROM production_operators')
        chat.text('/laporan')
        assert 'Total produk jadi baik' not in reply(c)['text'] and 'Laporan saya ·' not in reply(c)['text']


def test_cancelled_period_never_resurrected_by_multi_confirmation(client):
    with db.connect() as c:
        chat,items,start=setup(c);chat.text('/periode')
        chat.text(datetime.fromtimestamp(start,TZ).date().isoformat());chat.button('shift:')
        add(chat,items[0]['id'],'1');chat.button('itdone:')
        data=session(c)[1]
        saved=shifts.save(c,data,data['grams'],'telegram:123 (Own)','telegram',operator_id=1,items=data['items'],now=chat.now)
        production_items.cancel(c,start,1,'Dibatalkan admin','web:admin',now=chat.now)
        chat.tap('prod:'+data['nonce'])
        assert c.execute('SELECT status FROM production_hours').fetchone()[0]=='cancelled'
        assert c.execute('SELECT COUNT(*) FROM production_audit').fetchone()[0]==2
        # A new addition is independent; it does not revive the cancelled report.
        assert c.execute('SELECT grams FROM production_shift_entries').fetchone()[0]==1000


def test_direct_manual_hourly_after_item_draft_drops_old_shift_identity(client):
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat);add(chat,items[0]['id'],'1')
        chat.text('/periode');chat.text(datetime.fromtimestamp(start,TZ).date().isoformat());chat.button('legacyhours:');chat.text('05')
        data=session(c)[1]
        assert 'schedule_id' not in data and data['start']==start-7200
        chat.button('itdone:');chat.tap('prod:'+session(c)[1]['nonce'])
        record=c.execute('SELECT * FROM production_hours').fetchone()
        assert record['start']==start-7200 and record['period_end']==start-3600 and record['schedule_id'] is None


def test_item_transition_returns_new_nonce_with_matching_cancel_keyboard(client):
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat)
        for phase in ('pick','kg','summary','confirm'):
            stage,data,expires=session(c)
            buttons=[b['callback_data'] for row in reply(c)['reply_markup']['inline_keyboard'] for b in row if 'callback_data' in b]
            assert 'cancel:'+data['nonce'] in buttons
            if phase=='pick':chat.button('item:')
            elif phase=='kg':chat.text('1')
            elif phase=='summary':chat.button('itdone:')
        chat.button('cancel:')
        assert session(c) is None and c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==0


def test_worst_case_twenty_unicode_names_fit_telegram_and_no_analytics(client):
    from app import telegram_chat_items as helper
    with db.connect() as c:
        chat,_,start=setup(c,count=0)
        lines=[]
        for i in range(20):
            item=production_items.save_catalog(c,str(i)+'🟢'*78,True)
            lines.append({'item_id':item['id'],'item_name':item['name'],'grams':50000000})
        data={'multi':True,'items':lines,'grams':1000000000,'start':start,'end':start+43200,'schedule_id':1,'shift_number':1,'operator_name':'👤'*80}
        text,markup=bot.confirmation(c,data,reporter='🙋'*80)
        assert len(text.encode('utf-16-le'))//2<=4096
        assert all(len(b['callback_data'].encode())<=64 for row in markup['inline_keyboard'] for b in row)
        assert 'kWh' not in text and 'Rp/kg' not in text


def test_cross_shift_boundary_later_item_never_changes_locked_shift(client):
    with db.connect() as c:
        chat,items,start=setup(c)
        # Just before second shift completes: current shift is Shift2.
        chat.now=start+86400-12;begin(chat);add(chat,items[0]['id'],'1')
        first=session(c)[1].copy()
        assert first['shift_number']==2
        chat.button('itadd:',advance=20);add(chat,items[1]['id'],'2')
        data=session(c)[1]
        assert data['shift_number']==2 and data['start']==first['start'] and data['first_kg_at']==first['first_kg_at']
        chat.button('itdone:');chat.tap('prod:'+session(c)[1]['nonce'])
        assert c.execute('SELECT shift_number FROM production_shift_entries').fetchone()[0]==2


def test_twenty_items_end_to_end_rate_window_and_atomic_save(client):
    with db.connect() as c:
        chat,items,start=setup(c,count=20);begin(chat)
        for index,item in enumerate(items):
            if index:chat.button('itadd:',advance=10)
            # Each chosen item disappears; next unused item is first option.
            chat.button('item:',advance=10);chat.text('1',advance=10)
        data=session(c)[1]
        assert len(data['items'])==20 and data['grams']==20000
        chat.button('itdone:',advance=10);chat.tap('prod:'+session(c)[1]['nonce'],advance=10)
        entry_id=c.execute('SELECT id FROM production_shift_entries').fetchone()[0]
        assert len(entries.lines(c,entry_id))==20
        assert c.execute('SELECT COUNT(*) FROM production_entry_audit').fetchone()[0]==1


def test_history_uses_original_reporter_after_web_correction(client):
    with db.connect() as c:
        chat,_,start=setup(c,count=0)
        production.save_record(c,start-3600,1000,'telegram:123 (Original)','telegram',operator_id=1,now=chat.now)
        production.save_record(c,start-3600,2000,'web:admin','web','Correction fixture',1,now=chat.now)
        chat.text('/laporan')
        assert 'Total produk jadi baik: 2 kg' in reply(c)['text'] and 'versi 2' in reply(c)['text']


def test_history_delivery_role_recheck_suppresses_revoked_user(client):
    import asyncio
    import httpx
    from app import security, telegram_display_policy
    with db.connect() as c:
        chat,_,start=setup(c,count=0)
        production.save_record(c,start-3600,1000,'telegram:123 (Own)','telegram',operator_id=1,now=chat.now)
        chat.text('/laporan')
        payload=json.loads(c.execute('SELECT payload FROM telegram_outbox ORDER BY id DESC LIMIT 1').fetchone()[0])
        assert telegram_display_policy.for_dispatch(c,'bot','123',payload) is not None
        c.execute('UPDATE production_operators SET active=0')
        assert telegram_display_policy.for_dispatch(c,'bot','123',payload) is None


def test_multi_receipt_and_history_dispatch_mocked_only(client,monkeypatch):
    import asyncio
    import httpx
    from app import security
    token='12345:fixture-only-key'
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat);add(chat,items[0]['id'],'1');chat.button('itdone:');chat.tap('prod:'+session(c)[1]['nonce'])
        chat.text('/laporan')
        # Move two server-rendered messages into matching test-bot outbox.
        rows=c.execute("SELECT payload FROM telegram_outbox WHERE json_extract(payload,'$.body.text') LIKE 'Tersimpan%' OR json_extract(payload,'$.body.text') LIKE 'Laporan saya%' ORDER BY id").fetchall()
        c.execute('DELETE FROM telegram_outbox')
        import time
        now=time.time()
        for r in rows:
            body=json.loads(r[0])['body']
            bot.enqueue(c,'12345','123',body['text'],now,body.get('reply_markup'))
        cfg=db.settings(c)|{'telegram_token_encrypted':security.cipher().encrypt(token.encode()).decode()}
        c.execute('UPDATE settings SET value=?',(json.dumps(cfg),))
    sent=[]
    async def pause(_):pass
    monkeypatch.setattr(bot.asyncio,'sleep',pause)
    def transport(request):
        sent.append(json.loads(request.content));return httpx.Response(200,json={'ok':True})
    async def dispatch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            await bot.dispatch(client,token,'12345');await bot.dispatch(client,token,'12345')
    asyncio.run(dispatch())
    assert len(sent)==2 and all('Item 01' in r['text'] for r in sent)
    assert all('kWh' not in r['text'] and 'Rp/kg' not in r['text'] for r in sent)
