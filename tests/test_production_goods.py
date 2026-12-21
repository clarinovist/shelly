"""Unified goods registration; every write belongs to temporary SQLite."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from app import db, production_goods as goods, production_items as items, production_inventory as inventory
from test_app import client, login
from test_production_workflow_store import ledger

BASE = '/shelly/api/production/workflow'


def tables(c):
    return {r[0]: [tuple(v) for v in c.execute('SELECT * FROM "'+r[0]+'"')] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()}


def test_catalog_read_lists_legacy_without_backfill_or_name_guess(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        old = items.save_catalog(c, 'Pelet A', True)
        inventory.save_article(c, 'FG', 'Pelet A', 'product', 'web:admin')
        before = tables(c)
        rows = goods.catalog(c)
        assert len(rows) == 2 and sum(r['needs_code'] for r in rows) == 1
        assert next(r for r in rows if r['needs_code'])['production_item_id'] == old['id']
        assert tables(c) == before


def test_new_product_registration_creates_one_identity_not_stock_or_production(ledger, client, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    headers = login(client)
    result = client.post(BASE+'/articles', headers=headers, json={'code':'FG','name':'Pelet A','kind':'product'})
    assert result.status_code == 200, result.text
    product = result.json()
    assert product['production_item_id'] is not None
    catalog = client.get('/shelly/api/production/items').json()
    assert len(catalog) == 1 and catalog[0]['id'] == product['production_item_id']
    assert product['unit'] is None and product['grams_per_unit'] is None and product['opening_quantity'] is None
    with db.connect() as c:
        assert inventory.balances(c)[0]['balance'] is None
        for name in ('workflow_documents','workflow_movements','production_shift_entries','production_hours'):
            assert c.execute('SELECT COUNT(*) FROM '+name).fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM production_catalog_audit').fetchone()[0] == 1
        assert json.loads(c.execute('SELECT after_value FROM workflow_catalog_audit').fetchone()[0])['production_item_id'] == catalog[0]['id']
    assert client.post(BASE+'/articles', headers=headers, json={'code':'FG','name':'Pelet A','kind':'product'}).status_code == 409
    assert len(client.get('/shelly/api/production/items').json()) == 1


def test_explicit_legacy_attach_preserves_id_history_name_status_and_version(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        old = items.save_catalog(c, 'Pelet lama', False)
        with pytest.raises(ValueError, match='Nama/status'):
            goods.save(c, 'FG', 'Pelet baru', 'product', 'web:admin', production_item_id=old['id'], expected_item_updated=old['updated'])
        linked = goods.save(c, 'FG', old['name'], 'product', 'web:admin', active=False, production_item_id=old['id'], expected_item_updated=old['updated'])
        assert linked['production_item_id'] == old['id'] and len(items.catalog(c)) == 1
        assert len(goods.catalog(c)) == 1
        with pytest.raises(ValueError, match='sudah terhubung'):
            goods.save(c, 'FG2', old['name'], 'product', 'web:admin', active=False, production_item_id=old['id'], expected_item_updated=linked['item_updated'])
        with pytest.raises(ValueError, match='berubah'):
            goods.save(c, 'FG', 'Rename', 'product', 'web:admin', linked['id'], linked['version'], True, old['id'], old['updated'])
        changed = goods.save(c, 'FG', 'Pelet baru', 'product', 'web:admin', linked['id'], linked['version'], True, old['id'], linked['item_updated'])
        assert items.catalog(c)[0]['name'] == changed['name'] == 'Pelet baru'
        assert items.catalog(c, active_only=True)[0]['id'] == old['id']


def test_existing_article_attaches_explicitly_and_failed_save_rolls_back(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        old = items.save_catalog(c, 'Pelet A', True)
        article = inventory.save_article(c, 'FG', 'Pelet A', 'product', 'web:admin')
        before = tables(c)
        with pytest.raises(ValueError):
            goods.save(c, 'FG', 'Pelet A', 'product', 'web:admin', article['id'], 99, production_item_id=old['id'], expected_item_updated=old['updated'])
        assert tables(c) == before
        linked = goods.save(c, 'FG', 'Pelet A', 'product', 'web:admin', article['id'], 1, production_item_id=old['id'], expected_item_updated=old['updated'])
        assert linked['id'] == article['id'] and linked['production_item_id'] == old['id']
        assert len(goods.catalog(c)) == 1
        before = tables(c)
        c.execute("CREATE TRIGGER fail_goods_audit BEFORE INSERT ON workflow_catalog_audit BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with pytest.raises(sqlite3.IntegrityError):
            goods.save(c, 'NEW', 'Pelet B', 'product', 'web:admin')
        assert tables(c) == before


def test_unified_api_roles_and_legacy_write_guards_even_when_feature_disabled(ledger, client, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    headers = login(client)
    product = client.post(BASE+'/articles', headers=headers, json={'code':'FG','name':'Pelet A','kind':'product'}).json()
    item = client.get('/shelly/api/production/items').json()[0]
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'false')
    assert client.put('/shelly/api/production/items', headers=headers, json={'id':item['id'],'name':'Wrong'}).status_code == 409
    assert client.request('DELETE', '/shelly/api/production/items/'+str(item['id']), headers=headers, json={'expected_updated':item['updated']}).status_code == 409
    with db.connect() as c:
        c.execute('UPDATE workflow_meta SET version=99')
    assert client.put('/shelly/api/production/items', headers=headers, json={'id':item['id'],'name':'Wrong'}).status_code == 409
    with db.connect() as c:
        c.execute('UPDATE workflow_meta SET version=1')
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    headers = login(client, 'viewer')
    assert client.get(BASE+'/catalog').status_code == 200
    assert client.post(BASE+'/articles', headers=headers, json={'code':'NO','name':'No','kind':'product'}).status_code == 403
    assert client.request('DELETE', BASE+'/articles/'+str(product['id']), headers=headers, json={'expected_version':1,'expected_item_updated':product['item_updated']}).status_code == 403


def test_goods_delete_preserves_historical_snapshots_and_stale_guards(ledger):
    from test_production_workflow_integrity import batch_fixture
    from app import production_entries, production_shifts
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        day, config, value = batch_fixture(c)
        old = items.catalog(c)[0]
        # Existing fixture is linked already by explicit test-only reconciliation.
        prior = inventory.article(c, 2)
        period = production_shifts.resolve(c, day, 1, value.schedule_id)
        entry = production_entries.create(c, period, 8000, 'telegram:original', 'telegram', 'old-report-123456', operator_id=1, items=[{'item_id':old['id'],'grams':8000}])
        report = production_shifts.report(c, day, config)
        goods.delete(c, prior['id'], prior['version'], old['updated'], 'web:admin')
        assert production_entries.get(c, entry['id']) == entry
        assert production_shifts.report(c, day, config) == report
        assert goods.catalog(c) and all(r['id'] != prior['id'] for r in goods.catalog(c))
        assert not items.catalog(c) and items.catalog_required(c)
        assert inventory.article(c, 2)['active'] == 0
        with pytest.raises(ValueError):goods.delete(c, 2, prior['version'], old['updated'], 'web:admin')
        assert items.validate_lines(c, entry['items'], existing=entry['items']) == entry['items']
        assert not c.execute('PRAGMA foreign_key_check').fetchall()


def test_goods_only_finished_products_feed_telegram_and_receipts_stay_material_only(ledger):
    from app import telegram_chat_items
    from app.production_workflow_models import DocumentInput
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        goods.save(c, 'RAW', 'Bahan', 'material', 'web:admin')
        goods.save(c, 'SCRAP', 'Afal', 'afal', 'web:admin')
        product = goods.save(c, 'FG', 'Hasil', 'product', 'web:admin')
        data = {'items':[]}; telegram_chat_items.page(c, data)
        assert data['item_options'] == [{'item_id':product['production_item_id'], 'item_name':'Hasil'}]
        with pytest.raises(ValueError):
            DocumentInput.model_validate({'kind':'receipt','day':'2026-09-19','lines':[{'article_id':product['id'],'role':'output','quantity':'1'}]})
        goods.save(c, 'FG', 'Hasil', 'product', 'web:admin', product['id'], 1, False, product['production_item_id'], product['item_updated'])
        telegram_chat_items.page(c, data)
        assert data['item_options'] == []


def test_link_rename_and_delete_preserve_document_snapshots_and_telegram_guards(ledger):
    from app import production_workflow_store as store, telegram_chat_items
    from test_telegram_items import setup as setup_chat, begin, add
    from test_telegram_quick import session
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        chat, catalog, start = setup_chat(c, count=1)
        old = catalog[0]
        product = goods.save(c, 'FG', old['name'], 'product', 'web:admin', production_item_id=old['id'], expected_item_updated=old['updated'])
        raw = goods.save(c, 'RAW', 'Bahan', 'material', 'web:admin')
        draft = store.create(c, {'kind':'production','day':'2026-09-19','lines':[
            {'article_id':raw['id'],'role':'material','quantity':'10'},
            {'article_id':product['id'],'role':'output','quantity':'8'}]}, 'web:original', 'snapshot-preserved-01')
        begin(chat); add(chat, old['id'], '10'); chat.button('itdone:')
        action = 'prod:' + session(c)[1]['nonce']
        goods.save(c, 'FG', 'Nama baru', 'product', 'web:admin', product['id'], product['version'], False, old['id'], product['item_updated'])
        chat.tap(action)
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0] == 0
        assert store.get(c, draft['id']) == draft
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 0
        choices = {'items':[]};telegram_chat_items.page(c, choices)
        assert choices['item_options'] == []


def test_illegal_identity_changes_and_product_units_stay_unknown(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        a = goods.save(c, 'FG', 'Pelet A', 'product', 'web:admin')
        other = items.save_catalog(c, 'Pelet B', True)
        before = tables(c)
        for kwargs in [
            {'kind':'material'},
            {'production_item_id':other['id'], 'expected_item_updated':other['updated']},
            {'code':'CHANGED'},
        ]:
            args = dict(code='FG', name='Pelet A', kind='product', actor='web:admin', article_id=a['id'], expected_version=a['version'], expected_item_updated=a['item_updated'])
            with pytest.raises(ValueError):goods.save(c, **(args | kwargs))
            assert tables(c) == before
        with pytest.raises(ValueError):goods.save(c, 'RAW', 'Bahan', 'material', 'web:admin', production_item_id=other['id'], expected_item_updated=other['updated'])
        assert tables(c) == before


@pytest.mark.parametrize('code', ['FG', None])
def test_concurrent_duplicate_registration_only_one_pair(ledger, code):
    def create():
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            try:return goods.save(c, code, 'Hasil', 'product', 'web:admin')['id']
            except ValueError:return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        result=list(pool.map(lambda _:create(),range(2)))
    assert sum(x is not None for x in result)==1
    with db.connect() as c:
        assert len(items.catalog(c))==len(inventory.articles(c))==1
