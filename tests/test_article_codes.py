"""Automatic goods codes: temporary DB only, no migration or live backfill."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import db, production_goods as goods, production_inventory as inventory, production_items as items
from test_app import client, login
from test_production_goods import tables
from test_production_workflow_store import ledger

BASE = '/shelly/api/production/workflow'


@pytest.mark.parametrize('kind', ['material', 'product', 'afal'])
@pytest.mark.parametrize('code_input', [{}, {'code': ''}, {'code': None}])
def test_api_generates_code_and_keeps_it_on_update(ledger, client, monkeypatch, kind, code_input):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    headers = login(client)
    payload = {'name': 'Barang uji', 'kind': kind, **code_input}
    response = client.post(BASE + '/articles', headers=headers, json=payload)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['code'] == 'BRG-000001'
    assert saved['unit'] is saved['opening_quantity'] is saved['grams_per_unit'] is None
    assert (saved['production_item_id'] is not None) == (kind == 'product')
    updated = client.post(BASE + '/articles', headers=headers, json={
        **payload, 'id': saved['id'], 'expected_version': saved['version'],
        'expected_item_updated': saved['item_updated'], 'name': 'Nama baru', 'active': False,
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()['code'] == saved['code']
    assert updated.json()['production_item_id'] == saved['production_item_id']
    assert client.post(BASE + '/articles', headers=headers, json={
        **payload, 'id': saved['id'], 'expected_version': saved['version'],
        'expected_item_updated': saved['item_updated'],
    }).status_code == 409
    with db.connect() as c:
        audits = [json.loads(r[0]) for r in c.execute('SELECT after_value FROM workflow_catalog_audit')]
        assert len(audits) == 2 and all(r['code'] == saved['code'] for r in audits)
        assert inventory.balances(c)[0]['balance'] is None
        for table in ('workflow_documents', 'workflow_movements', 'production_shift_entries', 'production_hours'):
            assert c.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0] == 0


def test_generated_codes_skip_manual_case_insensitive_and_deleted_codes(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        # Next ID will be 3, but codes 3 and 4 are reserved (including a tombstone).
        deleted = goods.save(c, 'brg-000003', 'Barang dihapus', 'product', 'web:admin')
        goods.delete(c, deleted['id'], deleted['version'], deleted['item_updated'], 'web:admin')
        inventory.save_article(c, 'BRG-000004', 'Bahan nonaktif', 'material', 'web:admin', active=False)
        generated = goods.save(c, None, 'Barang baru', 'afal', 'web:admin')
        assert generated['code'] == 'BRG-000005'
        again = goods.save(c, '', 'Bahan baru', 'material', 'web:admin')
        assert again['code'] == 'BRG-000006'
        # Existing manually entered codes are neither normalized nor replaced.
        changed = goods.save(c, None, 'Bahan lama', 'material', 'web:admin', 2, 1)
        assert changed['code'] == 'BRG-000004'
        before = tables(c)
        with pytest.raises(ValueError, match='tidak dapat diganti'):
            goods.save(c, 'NEW-CODE', 'Bahan lama', 'material', 'web:admin', 2, 2)
        assert tables(c) == before


def test_legacy_auto_code_requires_explicit_save_preserves_identity_and_rolls_back(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        old = items.save_catalog(c, 'Item lama', False)
        before = tables(c)
        assert goods.catalog(c)[0]['code'] == ''
        assert tables(c) == before
        with pytest.raises(ValueError, match='berubah'):
            goods.save(c, None, old['name'], 'product', 'web:admin', active=False,
                       production_item_id=old['id'], expected_item_updated=old['updated'] - 1)
        assert tables(c) == before
        linked = goods.save(c, None, old['name'], 'product', 'web:admin', active=False,
                            production_item_id=old['id'], expected_item_updated=old['updated'])
        assert linked['code'] == 'BRG-000001'
        assert linked['production_item_id'] == old['id'] and linked['active'] == 0
        assert len(items.catalog(c)) == len(goods.catalog(c)) == 1
        before = tables(c)
        c.execute("CREATE TRIGGER fail_code_audit BEFORE INSERT ON workflow_catalog_audit BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with pytest.raises(sqlite3.IntegrityError):
            goods.save(c, None, 'Produk gagal', 'product', 'web:admin')
        assert tables(c) == before
        c.execute('DROP TRIGGER fail_code_audit')
        saved = goods.save(c, None, 'Produk berikutnya', 'product', 'web:admin')
        assert saved['code'] == 'BRG-000002'


def test_concurrent_auto_codes_are_unique(ledger):
    def create(index):
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            return goods.save(c, None, f'Produk {index}', 'product', 'web:admin')
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(create, range(8)))
    assert {r['code'] for r in results} == {f'BRG-{i:06d}' for i in range(1, 9)}
    with db.connect() as c:
        assert len(items.catalog(c)) == len(inventory.articles(c)) == 8
        assert not c.execute('PRAGMA foreign_key_check').fetchall()


@pytest.mark.parametrize('code', [' ', 'BAD CODE', 'x' * 41, 123])
def test_auto_code_does_not_accept_invalid_explicit_codes(ledger, client, monkeypatch, code):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    response = client.post(BASE + '/articles', headers=login(client), json={'name': 'Produk', 'kind': 'product', 'code': code})
    assert response.status_code in (409, 422)
    with db.connect() as c:
        assert inventory.articles(c) == items.catalog(c) == []


def test_auto_code_keeps_auth_and_csrf_guards(ledger, client, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    payload = {'name': 'Barang', 'kind': 'material'}
    assert client.post(BASE + '/articles', json=payload).status_code == 401
    login(client)
    assert client.post(BASE + '/articles', json=payload).status_code == 403
    headers = login(client, 'viewer')
    assert client.post(BASE + '/articles', headers=headers, json=payload).status_code == 403
    with db.connect() as c:
        assert inventory.articles(c) == []
