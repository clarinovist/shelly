import json
import pytest
from app import db, production_shifts as shifts
from test_app import client
from test_telegram_items import setup, begin, add
from test_telegram_quick import session, reply


def test_two_confirmed_submissions_same_shift_and_callback_retry(client):
    with db.connect() as c:
        chat, items, start = setup(c)
        for kg in ('100','150'):
            begin(chat); add(chat,items[0]['id'],kg); chat.button('itdone:')
            assert 'tambahan' in reply(c)['text'].lower()
            assert 'prod:' in str(reply(c)['reply_markup'])
            nonce=session(c)[1]['nonce']
            chat.tap('prod:'+nonce); chat.tap('prod:'+nonce)
            # Avoid hitting the real per-minute anti-spam guard in this long fixture.
            chat.now += 65
        rows=c.execute('SELECT * FROM production_shift_entries ORDER BY id').fetchall()
        assert [r['grams'] for r in rows] == [100000,150000]
        assert c.execute('SELECT COUNT(*) FROM production_entry_audit').fetchone()[0] == 2
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0] == 0
        report=shifts.report(c,rows[0]['operational_day'],db.settings(c),now=chat.now,include_legacy=False)
        current = next(r for r in report['rows'] if r['start'] == start+43200)
        assert current['kg'] == 250 and current['entry_count'] == 2
        assert current['in_progress'] and current['rp_per_kg'] is None
        chat.text('/laporan')
        assert '150 kg' in reply(c)['text'] and 'kWh' not in reply(c)['text']


def test_pre_release_confirmation_cannot_become_unconsented_addition(client):
    with db.connect() as c:
        chat,items,start=setup(c);begin(chat);add(chat,items[0]['id'],'10');chat.button('itdone:')
        data=session(c)[1]
        data.pop('entry_mode')
        c.execute("UPDATE telegram_sessions SET data=? WHERE bot='bot' AND user_id='123'",(json.dumps(data),))
        chat.tap('prod:'+data['nonce'])
        assert 'Draf shift lama' in reply(c)['text']
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==0


@pytest.mark.parametrize('guard',['revoke','stale','meter'])
def test_revocation_stale_and_meter_change_block_new_shift_entries(client,guard):
    with db.connect() as c:
        chat,items,start=setup(c)
        begin(chat);add(chat,items[0]['id'],'10');chat.button('itdone:')
        nonce=session(c)[1]['nonce']
        if guard=='revoke':c.execute('UPDATE production_operators SET active=0')
        if guard=='meter':c.execute("UPDATE production_config SET device='missing'")
        chat.tap('prod:'+nonce,advance=901 if guard=='stale' else 1)
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==0
