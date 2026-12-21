"""ManPro compatibility: explicit kg, manual afal, one read-only recap source."""
import hashlib
import json

import pytest
from pydantic import ValidationError

from app import db, production_goods as goods, production_inventory as inventory
from app import production_workflow_store as store, production_workflow_posting as posting
from app.production_workflow_models import DocumentInput
from test_app import client, login
from test_production_workflow_store import ledger, article, ready

BASE = '/shelly/api/production/workflow'


def production(**changes):
    return {'kind': 'production', 'day': '2026-09-19', 'shift_number': 1,
            'lines': [{'article_id': 1, 'role': 'output', 'quantity': '9.25', 'unit': 'kg'},
                      {'article_id': 2, 'role': 'material', 'quantity': '10', 'unit': 'kg'}],
            'afal_kg': '0,5', **changes}


def seed(c):
    article(c, 'FG', 'product')
    article(c, 'RAW')


def test_customer_optional_but_shipment_structure_preserved():
    value = DocumentInput.model_validate({'kind': 'shipment', 'day': '2026-09-19',
        'lines': [{'article_id': 1, 'role': 'output', 'quantity': '2', 'unit': 'kg'}]})
    assert value.customer == '' and value.lines[0].unit == 'kg'
    with pytest.raises(ValidationError):
        DocumentInput.model_validate(production(kind='shipment'))


def test_manual_afal_is_not_inferred_and_cannot_duplicate_stock_afal():
    assert DocumentInput.model_validate(production()).afal_kg == '0.5'
    assert DocumentInput.model_validate(production(afal_kg='0')).afal_kg == '0'
    assert DocumentInput.model_validate(production(afal_kg=None)).afal_kg is None
    for value in ['-1', 'NaN', 'Infinity', '1.1234567']:
        with pytest.raises(ValidationError):
            DocumentInput.model_validate(production(afal_kg=value))
    with pytest.raises(ValidationError):
        DocumentInput.model_validate(production(lines=production()['lines'] + [
            {'article_id': 3, 'role': 'afal', 'quantity': '1'}]))


def test_explicit_kg_is_audited_without_balance_backfill(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        old = goods.save(c, None, 'Old', 'material', 'web:admin')
        new = goods.save(c, None, 'New', 'product', 'web:admin', unit='kg')
        assert new['unit'] == 'kg' and new['grams_per_unit'] == '1000'
        assert new['opening_quantity'] is None and inventory.balance(c, new) is None
        assert inventory.article(c, old['id'])['unit'] is None
        updated = goods.save(c, old['code'], 'Old', 'material', 'web:admin', old['id'], 1, unit='kg')
        assert updated['unit'] == 'kg' and updated['version'] == 2
        audit = c.execute('SELECT after_value FROM workflow_catalog_audit ORDER BY id DESC').fetchone()
        assert json.loads(audit[0])['unit'] == 'kg'
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 0


def test_document_kg_snapshot_manual_afal_and_legacy_retry(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE'); seed(c)
        row = store.create(c, production(), 'web:admin', 'manual-afal-0001')
        assert row['payload']['afal_kg'] == '0.5'
        assert row['payload']['lines'][0]['unit'] == 'kg'
        assert inventory.article(c, 1)['unit'] is None, 'Draft must not mutate catalog'
        assert store.create(c, production(), 'web:admin', 'manual-afal-0001')['id'] == row['id']
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 0
        older_client = {k: v for k, v in production().items() if k != 'afal_kg'}
        with pytest.raises(ValueError, match='klien lama'):
            store.revise(c, row['id'], older_client, 'web:admin', 1, 'Klien lama mengoreksi')
        changed = store.revise(c, row['id'], production(afal_kg=None), 'web:admin', 1, 'Kosongkan secara eksplisit')
        assert changed['payload']['afal_kg'] is None
        legacy = {'kind': 'receipt', 'day': '2026-09-19', 'reference': '', 'customer': '', 'notes': '',
                  'operator_id': None, 'schedule_id': None, 'shift_number': None,
                  'lines': [{'article_id': 2, 'role': 'material', 'quantity': '10'}]}
        previous = store.create(c, legacy, 'web:admin', 'legacy-request-0001')
        old_hash = hashlib.sha256(json.dumps(legacy, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
        c.execute('UPDATE workflow_documents SET fingerprint=? WHERE id=?', (old_hash, previous['id']))
        assert store.create(c, legacy, 'web:admin', 'legacy-request-0001')['id'] == previous['id']
        ready(c, 1, unit='pcs')
        with pytest.raises(ValueError, match='Satuan'):
            store.create(c, production(), 'web:admin', 'bad-unit-0001')


def test_recap_all_pages_exact_units_status_and_filters(ledger, client, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE'); seed(c)
        for i in range(27):
            store.create(c, production(), 'web:admin', f'recap-page-{i:04}')
        cancelled = store.create(c, production(), 'web:admin', 'recap-cancel-0001')
        store.transition(c, cancelled, 'cancelled', 'web:admin', 'Cancel fixture')
        store.create(c, production(day='2026-09-18', shift_number=2, afal_kg=None), 'web:admin', 'recap-other-0001')
        old_lines = [{k: v for k, v in line.items() if k != 'unit'} for line in production()['lines']]
        store.create(c, production(lines=old_lines, afal_kg=None), 'web:admin', 'recap-unknown-0001')
        before = c.total_changes
        goods.catalog(c); inventory.balances(c)
        assert c.total_changes == before
    login(client, 'viewer')
    query = '?start_day=2026-09-19&end_day=2026-09-19&shift_number=1&product_id=1&limit=10'
    data = client.get(BASE + '/recap' + query).json()
    assert data['total'] == 29 and len(data['rows']) == 10
    kg = next(r for r in data['totals'] if r['unit'] == 'kg' and r['status'] == 'draft')
    assert kg['output'] == '249.75' and kg['afal'] == '13.5'
    unknown = next(r for r in data['totals'] if r['unit'] is None)
    assert unknown['output'] == '9.25'
    assert all(r['status'] != 'cancelled' for r in data['totals'])
    assert len(data['days']) == 2  # kg and unknown-unit buckets on same date
    assert client.get(BASE + '/recap?product_id=2').json()['total'] == 0
    assert client.get(BASE + '/recap?shift_number=2').json()['total'] == 1
    assert client.get(BASE + '/recap?start_day=2026-09-20&end_day=2026-09-01').status_code == 409
    assert client.get(BASE + '/recap?shift_number=4').status_code == 422
    exported = client.get(BASE + '/export?kind=production&shift_number=2').text
    assert 'afal_manual_kg' in exported and len(exported.strip().splitlines()) == 3
    assert client.post(BASE + '/articles', headers={'X-CSRF-Token': 'wrong'}, json={'name': 'Denied', 'kind': 'material', 'unit': 'kg'}).status_code == 403
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM workflow_audit').fetchone()[0] == 31
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 0


def test_api_explicit_kg_and_manual_afal_no_posting(ledger, client, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    headers = login(client)
    for kind in ['product', 'material']:
        r = client.post(BASE + '/articles', headers=headers, json={'name': kind, 'kind': kind, 'unit': 'kg'})
        assert r.status_code == 200 and r.json()['unit'] == 'kg'
    response = client.post(BASE + '/documents', headers=headers,
                           json={'document': production(), 'request_key': 'api-manual-0001'})
    assert response.status_code == 200, response.text
    identity = response.json()['id']
    assert client.post(BASE + f'/documents/{identity}/post', headers=headers, json={'expected_version': 1}).status_code == 409
    assert all(r['balance'] is None for r in client.get(BASE + '/stock').json())


def test_read_recap_separates_posted_cancelled_and_multi_product(ledger):
    from app.production_workflow_recap import recap
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE'); seed(c); article(c, 'FG2', 'product')
        multiple = production(lines=production()['lines'] + [{'article_id': 3, 'role': 'output', 'quantity': '1', 'unit': 'kg'}])
        draft = store.create(c, multiple, 'web:admin', 'multi-product-0001')
        posted = store.create(c, production(), 'web:admin', 'posted-recap-0001')
        store.transition(c, posted, 'posted', 'web:admin', 'Fixture status only')
        data = recap(c, product_id=3)
        assert data['total'] == 1 and data['rows'][0]['id'] == draft['id']
        assert data['totals'][0]['output'] == '10.25', 'Product filter selects whole documents, not invented cost allocation'
        data = recap(c)
        assert {b['status'] for b in data['totals']} == {'draft', 'posted'}
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 0


def test_explicit_kg_posting_links_once_and_manual_afal_is_not_stock(ledger, monkeypatch):
    from test_production_accumulation import fixture
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        day, _, schedule, _ = fixture(c)
        goods.save(c, None, 'Finished', 'product', 'web:admin', unit='kg')
        goods.save(c, None, 'Raw', 'material', 'web:admin', unit='kg')
        c.execute("UPDATE workflow_articles SET opening_quantity=CASE WHEN id=1 THEN '0' ELSE '100' END")
        row = store.create(c, production(day=day, schedule_id=schedule['id'], operator_id=1), 'web:admin', 'post-manual-0001')
        result = posting.finalize(c, row['id'], 'web:admin', 1)
        assert result['linked_entry_id'] is not None
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 1
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 2
        assert inventory.balances(c)[0]['balance'] == '9.25'
        with pytest.raises(ValueError):
            posting.finalize(c, row['id'], 'web:admin', 1)
        posting.cancel(c, row['id'], 'web:admin', 2, 'Cancel test fixture')
        assert inventory.balances(c)[0]['balance'] == '0'


def test_old_client_cannot_erase_explicit_unit_or_afal(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE'); seed(c)
        row = store.create(c, production(afal_kg=None), 'web:admin', 'unit-only-0001')
        older = production(afal_kg=None, lines=[{k: v for k, v in line.items() if k != 'unit'} for line in production()['lines']])
        with pytest.raises(ValueError, match='satuan eksplisit'):
            store.revise(c, row['id'], older, 'web:admin', 1, 'Older client correction')
        assert store.get(c, row['id'])['version'] == 1


def test_article_unit_change_rejects_historical_conversion_and_rolls_back(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        item = goods.save(c, None, 'Existing', 'product', 'web:admin')
        c.execute("UPDATE workflow_articles SET unit='pcs', grams_per_unit='25' WHERE id=?", (item['id'],))
        with pytest.raises(ValueError, match='Satuan lama'):
            goods.save(c, item['code'], 'Must roll back', 'product', 'web:admin', item['id'], 1, True,
                       item['production_item_id'], item['item_updated'], unit='kg')
        assert inventory.article(c, item['id'])['name'] == 'Existing'
        assert c.execute('SELECT name FROM production_items WHERE id=?', (item['production_item_id'],)).fetchone()[0] == 'Existing'
