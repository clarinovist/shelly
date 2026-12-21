"""Delete production masters without destroying reports or granting/revoking accounts."""
import json
import sqlite3

import pytest

from app import db, production, production_items as items, production_shifts as shifts
from test_app import client, login
from test_production_items import setup


def remove(client, kind, row, headers, **overrides):
    return client.request('DELETE', f'/shelly/api/production/{kind}/{row["id"]}',
                          json={'expected_updated': row['updated']} | overrides, headers=headers)


@pytest.mark.parametrize('kind', ['workers', 'items'])
def test_delete_auth_stale_repeat_and_no_resurrection(client, kind):
    headers = login(client)
    row = client.put(f'/shelly/api/production/{kind}', json={'name': 'Fixture'}, headers=headers).json()
    assert remove(client, kind, row, {}).status_code == 403
    assert remove(client, kind, row, {'Origin': headers['Origin']}).status_code == 403
    assert remove(client, kind, row, headers | {'Origin': 'https://other.invalid'}).status_code == 403
    assert remove(client, kind, row, headers, expected_updated=0.5).status_code == 409
    viewer = login(client, 'viewer')
    assert remove(client, kind, row, viewer).status_code == 403
    headers = login(client)
    assert remove(client, kind, row, headers).status_code == 200
    assert remove(client, kind, row, headers).status_code == 409
    assert client.get('/shelly/api/production/config').json()[kind] == []
    assert client.put(f'/shelly/api/production/{kind}', json={'id': row['id'], 'name': 'Resurrect', 'active': True}, headers=headers).status_code in (404, 409)
    replacement = client.put(f'/shelly/api/production/{kind}', json={'name': 'Fixture'}, headers=headers)
    assert replacement.status_code == 200
    assert replacement.json()['id'] != row['id']
    with db.connect() as c:
        deleted = dict(c.execute(f'SELECT * FROM production_{kind} WHERE id=?', (row['id'],)).fetchone())
        assert deleted['deleted_at'] and not deleted['active']
        audit = dict(c.execute('SELECT * FROM production_catalog_audit').fetchone())
        assert audit['kind'] == kind and audit['entity_id'] == row['id'] and audit['actor'] == 'web:admin'
        assert json.loads(audit['before_value'])['deleted_at'] is None
        assert json.loads(audit['after_value']) == deleted
        assert c.execute('PRAGMA foreign_key_check').fetchall() == []


def test_delete_preserves_history_metrics_correction_and_accounts(client):
    with db.connect() as c:
        start, day, cfg, p, a, b, lines = setup(c)
        shifts.save(c, p, 1250125, 'telegram:123 (Reporter)', 'telegram', operator_id=1, items=lines)
        worker = dict(c.execute('SELECT * FROM production_workers WHERE id=1').fetchone())
        tables = ('production_hours', 'production_record_items', 'production_audit', 'users', 'production_operators', 'telegram_owners', 'settings')
        before = {table: [tuple(r) for r in c.execute('SELECT * FROM ' + table)] for table in tables}
        summary = shifts.report(c, day, cfg)['summary']
    headers = login(client)
    for kind, row in [('workers', worker), ('items', a), ('items', b)]:
        assert remove(client, kind, row, headers).status_code == 200
    with db.connect() as c:
        for table in tables:
            assert [tuple(r) for r in c.execute('SELECT * FROM ' + table)] == before[table]
        assert shifts.report(c, day, cfg)['summary'] == summary
        with pytest.raises(production.ProductionError):
            items.validate_lines(c, lines)
        assert items.validate_lines(c, lines, existing=lines) == lines
        shifts.save(c, p, 1250125, 'web:admin', 'web', 'Koreksi setelah delete', 1, operator_id=1, items=lines)
        assert items.record_lines(c, start) == lines
        with pytest.raises(production.ProductionError):
            shifts.save(c, shifts.resolve(c, day, 2, p['schedule_id']), 1250125, 'web:admin', 'web', operator_id=1, items=lines)
    options = client.get('/shelly/api/production/history/options').json()
    assert worker['id'] in [r['id'] for r in options['workers']]
    assert a['id'] in [r['id'] for r in options['items']]
    assert client.get('/shelly/api/production/items').json() == []
    assert client.get('/shelly/api/production/config').json()['items_required'] is True
    url = f'/shelly/api/production/history?start_day={day}&end_day={day}&operator_id=1&item_id={a["id"]}'
    assert client.get(url).json()['total'] == 1
    exported = client.get(f'/shelly/api/production/history/export?start_day={day}&end_day={day}').text
    assert 'Pelet A' in exported and 'Budi' in exported


@pytest.mark.parametrize('kind', ['workers', 'items'])
def test_delete_validation_unauthenticated_and_audit_rollback(client, kind):
    assert client.request('DELETE', f'/shelly/api/production/{kind}/1', json={'expected_updated': 1}, headers={'Origin': 'https://suryakita.biz.id'}).status_code == 401
    headers = login(client)
    row = client.put(f'/shelly/api/production/{kind}', json={'name': 'Fixture'}, headers=headers).json()
    for identifier in (0, -1, 2**63, 'bad'):
        assert remove(client, kind, row | {'id': identifier}, headers).status_code == 422
    for value in (True, '1', -1, None):
        assert remove(client, kind, row, headers, expected_updated=value).status_code == 422
    assert remove(client, kind, row | {'id': 999}, headers).status_code == 409
    with db.connect() as c:
        c.execute("CREATE TRIGGER reject_delete_audit BEFORE INSERT ON production_catalog_audit BEGIN SELECT RAISE(ABORT,'fixture failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        remove(client, kind, row, headers)
    with db.connect() as c:
        assert dict(c.execute(f'SELECT * FROM production_{kind}').fetchone()) == row
        assert c.execute('SELECT COUNT(*) FROM production_catalog_audit').fetchone()[0] == 0


@pytest.mark.parametrize('kind', ['workers', 'items'])
def test_delete_concurrent_only_one_commits_and_stale_edit(client, kind):
    from concurrent.futures import ThreadPoolExecutor
    headers = login(client)
    row = client.put(f'/shelly/api/production/{kind}', json={'name': 'Fixture'}, headers=headers).json()
    updated = client.put(f'/shelly/api/production/{kind}', json={'id': row['id'], 'name': 'Renamed'}, headers=headers).json()
    assert remove(client, kind, row, headers).status_code == 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: remove(client, kind, updated, headers).status_code, range(2)))
    assert sorted(statuses) == [200, 409]
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM production_catalog_audit').fetchone()[0] == 1


@pytest.mark.parametrize('kind', ['workers', 'items'])
def test_deleted_entries_do_not_consume_master_limit(client, kind):
    headers = login(client)
    with db.connect() as c:
        c.executemany(f'INSERT INTO production_{kind}(name,active,updated) VALUES (?,1,1)',
                      [(f'Fixture {i}',) for i in range(100)])
    assert client.put(f'/shelly/api/production/{kind}', json={'name': 'Extra'}, headers=headers).status_code in (400, 409)
    assert remove(client, kind, {'id': 1, 'updated': 1}, headers).status_code == 200
    replacement = client.put(f'/shelly/api/production/{kind}', json={'name': 'Fixture 0'}, headers=headers)
    assert replacement.status_code == 200 and replacement.json()['id'] == 101
    assert client.put(f'/shelly/api/production/{kind}', json={'name': 'Extra'}, headers=headers).status_code in (400, 409)


@pytest.mark.parametrize('kind', ['workers', 'items'])
@pytest.mark.parametrize('stage', ['choice', 'confirm'])
def test_telegram_deleted_master_stale_buttons_do_not_save(client, kind, stage):
    from app import production_catalog
    from test_telegram_items import setup as setup_chat, begin, add
    from test_telegram_quick import session, reply
    with db.connect() as c:
        chat, catalog, start = setup_chat(c, count=1)
        if stage == 'confirm':
            begin(chat); add(chat, catalog[0]['id'], '10'); chat.button('itdone:')
            action = 'prod:' + session(c)[1]['nonce']
        else:
            chat.text('/produksi')
            # Identity is already linked; deletion is tested at the item-choice stage.
            action = next(b['callback_data'] for row in reply(c)['reply_markup']['inline_keyboard'] for b in row if b.get('callback_data', '').startswith('item:'))
        row = dict(c.execute(f'SELECT * FROM production_{kind}').fetchone())
        production_catalog.delete(c, kind, row['id'], row['updated'], 'web:admin')
        chat.tap(action)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM production_audit').fetchone()[0] == 0
        chat.text('/batal'); chat.text('/produksi')
        if kind == 'items':
            assert session(c)[0] == 'item_pick' and not session(c)[1]['item_options']
            # Even after every item is deleted, neither website nor bot reverts to scalar.
            with pytest.raises(production.ProductionError, match='rincian item'):
                production.save_record(c, start-3600, 1000, 'web:admin', 'web', operator_id=1, now=chat.now)
        else:
            assert session(c) is None and 'belum terhubung' in reply(c)['text']


def test_delete_migration_additive_repeatable(client):
    with db.connect() as c:
        setup(c)
        c.execute('DROP TABLE production_catalog_audit')
        for kind in ('workers', 'items'):
            c.execute(f'ALTER TABLE production_{kind} DROP COLUMN deleted_at')
        before = {kind: [dict(r) for r in c.execute(f'SELECT * FROM production_{kind}')] for kind in ('workers', 'items')}
    db.initialize(); db.initialize()
    with db.connect() as c:
        for kind, rows in before.items():
            migrated = [dict(r) for r in c.execute(f'SELECT * FROM production_{kind}')]
            assert migrated == [row | {'deleted_at': None} for row in rows]
        assert c.execute('SELECT COUNT(*) FROM production_catalog_audit').fetchone()[0] == 0
