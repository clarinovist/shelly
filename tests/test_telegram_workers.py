"""Fixed worker identity never substitutes for reporter authorization."""
import json

import pytest

from app import db, production, telegram_production as bot
from test_app import client
from test_production import update
from test_telegram_chat_ui import action_for, buttons, seed_stage, setup_quick, tap
from test_telegram_quick import count, reply, session


def test_bare_kg_opens_linked_prompt_without_silently_saving_it(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        bot.process_update(c, 'bot', update(1, '300', now), now)
        assert session(c)[0] == 'quick_kg' and 'grams' not in session(c)[1]
        assert session(c)[1]['operator_id'] == 1
        assert 'belum disimpan' in reply(c)['text']
        bot.process_update(c, 'bot', update(2, '400', now), now)
        assert session(c)[1]['grams'] == 400000 and count(c) == 0


def test_linked_worker_is_reused_for_each_new_report(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, 'confirm')
        data = session(c)[1]
        assert data['operator_id'] == 1 and data['operator_name'] != 'Operator'
        assert 'Operator: ' + data['operator_name'] in reply(c)['text']
        assert 'Pelapor: Operator (ID 123)' in reply(c)['text']
        bot.process_update(c, 'bot', tap(4, action_for(c, 'Konfirmasi & simpan')), now)
        record = dict(c.execute('SELECT * FROM production_hours').fetchone())
        assert record['operator_id'] == 1 and record['operator_name'] == data['operator_name']
        assert record['reported_by'] == 'telegram:123 (Operator)' and session(c) is None
        bot.process_update(c, 'bot', tap(5, action_for(c, 'Input produksi')), now)
        assert session(c)[0] == 'quick_kg' and session(c)[1]['operator_id'] == 1
        assert not any(b.get('callback_data', '').startswith('worker:') for b in buttons(c))


@pytest.mark.parametrize('change', ['inactive', 'renamed', 'deleted'])
@pytest.mark.parametrize('at_stage', ['quick_kg', 'confirm'])
def test_worker_changes_require_restart_before_save(client, change, at_stage):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, at_stage)
        message = update(10, '500', now) if at_stage == 'quick_kg' else tap(10, action_for(c, 'Konfirmasi & simpan'))
        before = session(c)
        if change == 'inactive': c.execute('UPDATE production_workers SET active=0')
        elif change == 'renamed': c.execute("UPDATE production_workers SET name='Nama Baru'")
        else: c.execute('UPDATE production_workers SET deleted_at=?', (now,))
        bot.process_update(c, 'bot', message, now + 1)
        assert count(c) == 0 and session(c) == before
        assert 'operator' in reply(c)['text'].lower() and '/batal' in reply(c)['text']


@pytest.mark.parametrize('action', ['worker:{nonce}:2', 'workersnext:{nonce}', 'workersprev:{nonce}', 'worker:old:1'])
def test_worker_choice_callbacks_cannot_change_linked_identity(client, action):
    with db.connect() as c:
        now, _ = setup_quick(c)
        c.execute("INSERT INTO production_workers(id,name,active,updated) VALUES (2,'Sari',1,?)", (now,))
        seed_stage(c, now, 'quick_kg')
        before = session(c)
        bot.process_update(c, 'bot', tap(10, action.format(nonce=before[1]['nonce'])), now + 1)
        assert session(c) == before and count(c) == 0
        assert 'kedaluwarsa' in reply(c)['text']


def test_period_command_preserves_linked_worker_and_kg(client):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, 'confirm')
        before = session(c)[1]
        bot.process_update(c, 'bot', update(10, '/periode', now), now + 1)
        current = session(c)[1]
        assert current['operator_id'] == before['operator_id']
        assert current['operator_name'] == before['operator_name']
        assert current['grams'] == before['grams'] and current['nonce'] != before['nonce']
        assert session(c)[0] == 'date'


def test_old_legacy_confirmation_without_worker_cannot_be_saved(client):
    with db.connect() as c:
        now, start = setup_quick(c)
        legacy = {'start': start, 'grams': 1000, 'device': 'meter1', 'nonce': 'legacy'}
        c.execute('INSERT INTO telegram_sessions VALUES (?,?,?,?,?)', ('bot', '123', 'confirm', json.dumps(legacy), now + 900))
        bot.process_update(c, 'bot', tap(1, 'prod:legacy'), now)
        assert count(c) == 0 and '/batal' in reply(c)['text']
        assert session(c)[1] == legacy


@pytest.mark.parametrize('guard', ['revoked_reporter', 'owner', 'other_user', 'expired', 'group'])
def test_linked_identity_respects_all_reporter_guards(client, guard):
    with db.connect() as c:
        now, _ = setup_quick(c)
        seed_stage(c, now, 'confirm')
        before = session(c)
        action = action_for(c, 'Konfirmasi & simpan')
        cb = tap(10, action)
        if guard == 'revoked_reporter': c.execute('UPDATE production_operators SET active=0')
        elif guard == 'owner':
            c.execute('INSERT INTO telegram_owners(name,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,1,?,?,?)',
                      ('Owner', '123', 'bot', now, now))
        elif guard == 'other_user':
            c.execute('INSERT INTO production_operators VALUES (?,?,1,?)', ('456', 'Other', now))
            cb = tap(10, action, user=456)
        elif guard == 'expired': now += 901
        else: cb['callback_query']['message']['chat']['type'] = 'group'
        bot.process_update(c, 'bot', cb, now)
        assert count(c) == 0
        if guard in ('revoked_reporter', 'owner', 'expired'): assert session(c) is None
        else: assert session(c) == before


def test_one_reporter_cannot_choose_different_worker_for_late_report(client):
    with db.connect() as c:
        now, start = setup_quick(c)
        c.execute("INSERT INTO production_workers(id,name,active,updated) VALUES (2,'Sari',1,?)", (now,))
        seed_stage(c, now, 'confirm')
        bot.process_update(c, 'bot', tap(10, action_for(c, 'Konfirmasi & simpan')), now)
        assert session(c) is None
        bot.process_update(c, 'bot', tap(11, 'nav:period'), now)
        state = session(c)
        assert state[1]['operator_id'] == 1
        bot.process_update(c, 'bot', tap(12, f'worker:{state[1]["nonce"]}:2'), now)
        assert session(c) == state
        for uid, text in enumerate(['hari ini', '13', '200'], 13):
            bot.process_update(c, 'bot', update(uid, text, now), now)
        assert session(c)[1]['operator_id'] == 1
        bot.process_update(c, 'bot', tap(16, action_for(c, 'Konfirmasi & simpan')), now)
        rows = [dict(r) for r in c.execute('SELECT * FROM production_hours ORDER BY start DESC')]
        assert [(r['start'], r['operator_id'], r['grams']) for r in rows] == [(start, 1, 1000500), (start - 3600, 1, 200000)]
        assert {r['reported_by'] for r in rows} == {'telegram:123 (Operator)'}
        assert count(c, 'production_audit') == 2 and session(c) is None


def test_website_correction_keeps_original_telegram_reporter_and_worker_snapshot(client):
    with db.connect() as c:
        now, start = setup_quick(c)
        seed_stage(c, now, 'confirm')
        bot.process_update(c, 'bot', tap(10, action_for(c, 'Konfirmasi & simpan')), now)
        before = dict(c.execute('SELECT * FROM production_hours').fetchone())
        c.execute("UPDATE production_workers SET name='Renamed',active=0")
        record = production.save_record(c, start, 500000, 'admin', 'web', 'Koreksi berat', 1, now=now)
        assert record['reported_by'] == before['reported_by'] == 'telegram:123 (Operator)'
        assert record['operator_name'] == before['operator_name']
        assert count(c, 'production_audit') == 2
