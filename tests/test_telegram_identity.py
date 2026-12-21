"""Fixed Telegram identities: isolated SQLite and handler calls, never live Telegram."""
import json

import pytest

from app import db, production, telegram_production as bot
from test_app import client, login
from test_production import setup_bot, update, yesterday_start
from test_telegram_quick import session, reply, callback, count


def register(client, operator_id=1, **extra):
    return client.put('/shelly/api/production/reporters', json={
        'telegram_id': '123', 'name': 'Reporter', 'operator_id': operator_id, **extra,
    }, headers=login(client))


def prepare():
    now = yesterday_start() + 15 * 3600 + 300
    with db.connect() as c:
        setup_bot(c, now - 3900)
    return now


def test_admin_link_skips_choice_but_still_requires_confirmation(client):
    now = prepare()
    assert register(client).status_code == 200
    with db.connect() as c:
        welcome = update(0, '/start', now)
        welcome['message']['from'].update(first_name='Spoofed name', username='not-the-worker')
        bot.process_update(c, 'bot', welcome, now)
        assert 'Spoofed name' not in reply(c)['text']
        assert 'Halo, Budi 👋' in reply(c)['text'] and 'ID Telegram Anda: 123' in reply(c)['text']
        assert session(c) is None
        bot.process_update(c, 'bot', update(1, '/produksi', now), now)
        assert session(c)[0] == 'quick_kg'
        assert session(c)[1]['operator_id'] == 1
        assert 'Operator: Budi' in reply(c)['text']
        assert 'worker:' not in json.dumps(reply(c))
        bot.process_update(c, 'bot', update(2, '1000,5', now), now)
        draft = session(c)[1]
        assert draft['grams'] == 1000500 and count(c) == 0
        bot.process_update(c, 'bot', callback(3, draft['nonce']), now)
        bot.process_update(c, 'bot', callback(4, draft['nonce']), now)
        assert count(c) == count(c, 'production_audit') == 1
        row = c.execute('SELECT * FROM production_hours').fetchone()
        assert row['operator_id'] == 1 and row['reported_by'] == 'telegram:123 (Reporter)'
        bot.process_update(c, 'bot', update(5, '/produksi', now), now)
        assert session(c)[0] == 'quick_kg' and session(c)[1]['operator_id'] == 1


@pytest.mark.parametrize('command', ['/produksi', '/periode', '300'])
def test_unlinked_sender_is_not_inferred_from_same_name_or_single_worker(client, command):
    now = prepare()
    # Explicitly unlink, including when fixtures are updated for linked reporters.
    response = register(client, None)
    assert response.status_code == 200
    with db.connect() as c:
        c.execute("UPDATE production_operators SET name='Budi'")
        bot.process_update(c, 'bot', update(1, command, now), now)
        assert session(c) is None and count(c) == 0
        assert 'hubungkan' in reply(c)['text'].lower() and 'admin' in reply(c)['text']
        assert 'worker:' not in json.dumps(reply(c))


@pytest.mark.parametrize('value,code', [(True,422), ('1',422), (0,422), (2**63,422), (999,400)])
def test_link_validation(client, value, code):
    prepare()
    assert register(client, value).status_code == code


def test_config_exposes_link_and_omitted_field_preserves_it(client):
    prepare()
    assert register(client).status_code == 200
    row = client.get('/shelly/api/production/config').json()['reporters'][0]
    assert row['operator_id'] == 1 and row['operator_name'] == 'Budi'
    assert client.put('/shelly/api/production/operators', json={'telegram_id':'123','name':'Renamed reporter'}, headers=login(client)).status_code == 200
    assert client.get('/shelly/api/production/config').json()['reporters'][0]['operator_id'] == 1
    assert register(client, None).status_code == 200
    assert client.get('/shelly/api/production/config').json()['reporters'][0]['operator_id'] is None


def test_relink_invalidates_pending_draft_not_history(client):
    now = prepare()
    assert register(client).status_code == 200
    with db.connect() as c:
        c.execute("INSERT INTO production_workers(id,name,active,updated) VALUES (2,'Sari',1,?)", (now,))
        bot.process_update(c, 'bot', update(1, '/produksi', now), now)
        bot.process_update(c, 'bot', update(2, '50', now), now)
        nonce = session(c)[1]['nonce']
    assert register(client, 2).status_code == 200
    with db.connect() as c:
        assert session(c) is None
        bot.process_update(c, 'bot', callback(3, nonce), now)
        assert count(c) == 0
        bot.process_update(c, 'bot', update(4, '/produksi', now), now)
        assert session(c)[1]['operator_id'] == 2


@pytest.mark.parametrize('change', ['inactive','deleted','renamed','relink','unlink'])
def test_binding_rechecked_before_confirmation_even_if_session_not_cleared(client, change):
    now = prepare()
    assert register(client).status_code == 200
    with db.connect() as c:
        bot.process_update(c, 'bot', update(1, '/produksi', now), now)
        bot.process_update(c, 'bot', update(2, '50', now), now)
        original = session(c)
        if change == 'inactive': c.execute('UPDATE production_workers SET active=0')
        elif change == 'deleted': c.execute('UPDATE production_workers SET deleted_at=?', (now,))
        elif change == 'renamed': c.execute("UPDATE production_workers SET name='New name'")
        elif change == 'unlink': c.execute('DELETE FROM production_reporter_workers')
        else:
            c.execute("INSERT INTO production_workers(id,name,active,updated) VALUES (2,'Sari',1,?)", (now,))
            c.execute('UPDATE production_reporter_workers SET operator_id=2')
        bot.process_update(c, 'bot', callback(3, original[1]['nonce']), now)
        assert count(c) == 0 and session(c) == original
        assert '/batal' in reply(c)['text']
        bot.process_update(c, 'bot', update(4, '/batal', now), now)
        assert session(c) is None


def test_old_worker_buttons_cannot_choose_other_identity(client):
    now = prepare()
    assert register(client).status_code == 200
    with db.connect() as c:
        legacy = {'nonce':'legacy', 'worker_options':[{'id':1,'name':'Budi'}]}
        c.execute('INSERT INTO telegram_sessions VALUES (?,?,?,?,?)', ('bot','123','worker',json.dumps(legacy),now+900))
        cb = callback(1, 'legacy:1', 'worker')
        bot.process_update(c, 'bot', cb, now)
        assert session(c)[1] == legacy and count(c) == 0
        assert 'worker:' not in json.dumps(reply(c))
        assert '/batal' in reply(c)['text']


@pytest.mark.parametrize('role', ['anonymous', 'viewer', 'no_csrf'])
def test_link_endpoint_requires_admin_and_csrf(client, role):
    prepare()
    headers = {} if role == 'anonymous' else login(client, 'viewer' if role == 'viewer' else 'admin')
    if role == 'no_csrf': headers = {}
    response = client.put('/shelly/api/production/reporters', json={'telegram_id':'123','name':'Reporter','operator_id':1}, headers=headers)
    assert response.status_code == (401 if role == 'anonymous' else 403)
    with db.connect() as c:
        assert c.execute('SELECT actor FROM production_reporter_workers').fetchone()[0] == 'fixture'


@pytest.mark.parametrize('state', ['inactive', 'deleted'])
def test_new_link_to_unavailable_worker_rejected(client, state):
    prepare()
    with db.connect() as c:
        c.execute('DELETE FROM production_reporter_workers')
        if state == 'inactive': c.execute('UPDATE production_workers SET active=0')
        else: c.execute('UPDATE production_workers SET deleted_at=1')
    assert register(client).status_code == 400
    with db.connect() as c:
        assert not c.execute('SELECT * FROM production_reporter_workers').fetchall()


def test_additive_migration_does_not_infer_links_or_change_existing_rows(client):
    now = prepare()
    with db.connect() as c:
        production.save_record(c, now-3900, 1000, 'telegram:123 (Operator)', 'telegram', now=now, operator_id=1)
        c.execute('DROP TABLE production_reporter_workers')
        names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        before = {name:[tuple(r) for r in c.execute(f'SELECT * FROM {name}')] for name in names}
    db.initialize()
    db.initialize()
    with db.connect() as c:
        assert not c.execute('SELECT * FROM production_reporter_workers').fetchall()
        assert {name:[tuple(r) for r in c.execute(f'SELECT * FROM {name}')] for name in names} == before
        assert c.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert not c.execute('PRAGMA foreign_key_check').fetchall()


def test_relink_preserves_history_and_greets_new_identity(client):
    now = prepare()
    with db.connect() as c:
        production.save_record(c, now-3900, 1000, 'telegram:123 (Original reporter)', 'telegram', now=now, operator_id=1)
        before = tuple(c.execute('SELECT * FROM production_hours').fetchone())
        audit = tuple(c.execute('SELECT * FROM production_audit').fetchone())
        c.execute("INSERT INTO production_workers(id,name,active,updated) VALUES (2,'Sari',1,?)", (now,))
    assert register(client, 2).status_code == 200
    with db.connect() as c:
        assert tuple(c.execute('SELECT * FROM production_hours').fetchone()) == before
        assert tuple(c.execute('SELECT * FROM production_audit').fetchone()) == audit
        bot.process_update(c, 'bot', update(1, '/start', now), now)
        assert 'Halo, Sari 👋' in reply(c)['text']
        bot.process_update(c, 'bot', update(2, '/laporan', now), now)
        assert 'Budi' in reply(c)['text'] and '1 kg' in reply(c)['text']


@pytest.mark.parametrize('action', ['nav:menu','nav:resume','nav:input','nav:period'])
def test_navigation_does_not_expose_or_renew_invalid_identity_draft(client, action):
    now = prepare()
    with db.connect() as c:
        bot.process_update(c, 'bot', update(1, '/produksi', now), now)
        original = session(c)
        c.execute('DELETE FROM production_reporter_workers')
        cb = callback(2, 'unused'); cb['callback_query']['data'] = action
        bot.process_update(c, 'bot', cb, now+10)
        assert session(c) == original and count(c) == 0
        assert 'hubungkan' in reply(c)['text'] and 'worker:' not in json.dumps(reply(c))


@pytest.mark.parametrize('command', ['/start', '/bantuan'])
def test_unlinked_help_in_item_mode_still_explains_identity_setup(client, command):
    from app import production_items
    now = prepare()
    with db.connect() as c:
        c.execute('DELETE FROM production_reporter_workers')
        production_items.save_catalog(c, 'Pellet', True)
        bot.process_update(c, 'bot', update(1, command, now), now)
        assert 'hubungkan ID Telegram' in reply(c)['text']
        assert 'Operator produksi tetap' in reply(c)['text']
        assert session(c) is None


def test_second_private_account_gets_its_own_linked_greeting_and_draft(client):
    now = prepare()
    with db.connect() as c:
        c.execute("INSERT INTO production_workers(id,name,active,updated) VALUES (2,'Sari',1,?)", (now,))
        c.execute("INSERT INTO production_operators VALUES ('456','Other reporter',1,?)", (now,))
        c.execute("INSERT INTO production_reporter_workers VALUES ('456',2,'fixture',?)", (now,))
        bot.process_update(c, 'bot', update(1, '/start', now, user='123'), now)
        assert 'Halo, Budi 👋' in reply(c)['text'] and 'Sari' not in reply(c)['text']
        bot.process_update(c, 'bot', update(2, '/start', now, user='456'), now)
        assert 'Halo, Sari 👋' in reply(c)['text'] and 'Budi' not in reply(c)['text']
        bot.process_update(c, 'bot', update(3, '/produksi', now, user='456'), now)
        draft = json.loads(c.execute("SELECT data FROM telegram_sessions WHERE user_id='456'").fetchone()[0])
        assert draft['operator_id'] == 2 and draft['operator_name'] == 'Sari'
        assert session(c) is None and count(c) == 0
