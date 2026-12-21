"""New workflow only. Every write is to pytest's temporary SQLite."""
import importlib
import json
import sqlite3
from decimal import Decimal
from datetime import datetime, timedelta

import pytest
from app import db
from app.production_workflow_models import DocumentInput
from test_app import client  # isolated existing schema/roles, never live data


def mod(name):
    return importlib.import_module('app.production_' + name)


@pytest.fixture
def ledger(client):
    schema = mod('workflow_schema')
    with db.connect() as c:
        before = c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'workflow_%'").fetchone()[0]
        assert before == 0
        schema.install(c)
        schema.install(c)
    return schema


def article(c, code='MAT', kind='material'):
    return mod('inventory').save_article(c, code, code, kind, 'web:admin')


def body(kind='receipt', article_id=1, quantity='10', **changes):
    return DocumentInput.model_validate({'kind': kind, 'day': '2026-09-19', 'lines': [{'article_id': article_id, 'role': 'output' if kind == 'shipment' else 'material', 'quantity': quantity}], **changes})


def create(c, value=None, key='new-request-0001'):
    return mod('workflow_store').create(c, value or body(), 'web:admin', key)


def ready(c, identity, unit='kg', opening='0', factor=None, output_id=None):
    # Test-only reconciliation. There is deliberately no live setup API/seed.
    c.execute('UPDATE workflow_articles SET unit=?,opening_quantity=?,grams_per_unit=?,production_item_id=? WHERE id=?',
              (unit, opening, factor, output_id, identity))


def test_explicit_schema_does_not_change_existing_tables(ledger):
    with db.connect() as c:
        assert ledger.ready(c)
        assert c.execute('SELECT COUNT(*) FROM workflow_documents').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 0


def test_draft_unknown_units_never_posts_and_retry_is_idempotent(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        article(c)
        r = create(c)
        assert r['status'] == 'draft'
        assert r['payload']['lines'][0]['unit'] is None
        assert mod('inventory').balances(c)[0]['balance'] is None
        assert create(c)['id'] == r['id']
        assert c.execute('SELECT COUNT(*) FROM workflow_audit').fetchone()[0] == 1
        with pytest.raises(ValueError):
            create(c, body(quantity='11'))
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 0


def test_catalog_identity_audit_and_draft_version_guards(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        a = article(c)
        with pytest.raises(ValueError):
            article(c, 'mat')
        r = create(c)
        revised = mod('workflow_store').revise(c, r['id'], body(quantity='12'), 'web:admin', 1, 'Koreksi jumlah')
        assert revised['version'] == 2
        assert create(c)['id'] == r['id']
        with pytest.raises(ValueError):
            mod('workflow_store').revise(c, r['id'], body(), 'web:admin', 1, 'Versi basi')
        mod('inventory').save_article(c, 'MAT', 'Nama baru', 'material', 'web:admin', a['id'], 1, False)
        assert mod('workflow_store').get(c, r['id'])['payload']['lines'][0]['name'] == 'MAT'
        assert create(c)['id'] == r['id']  # committed retry precedes mutable master validation
        assert len(mod('workflow_store').audit(c, r['id'])) == 2


def test_posting_requires_both_gate_and_reconciled_units(ledger, monkeypatch):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        article(c); r = create(c)
        with pytest.raises(ValueError, match='aktif'):
            mod('workflow_posting').finalize(c, r['id'], 'web:admin', 1)
        monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
        with pytest.raises(ValueError, match='satuan|Satuan'):
            mod('workflow_posting').finalize(c, r['id'], 'web:admin', 1)
        assert mod('workflow_store').get(c, r['id'])['status'] == 'draft'


def test_receipt_decimal_stock_and_reversal_are_exact(ledger, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        article(c); ready(c, 1, unit='unit-uji')
        r = create(c, body(quantity='0.1'))
        post = mod('workflow_posting').finalize(c, r['id'], 'web:admin', 1)
        assert post['status'] == 'posted'
        assert mod('inventory').balances(c)[0]['balance'] == '0.1'
        with pytest.raises(ValueError):
            mod('workflow_posting').finalize(c, r['id'], 'web:admin', 1)
        cancelled = mod('workflow_posting').cancel(c, r['id'], 'web:admin', 2, 'Penerimaan salah')
        assert cancelled['status'] == 'cancelled'
        assert mod('inventory').balances(c)[0]['balance'] == '0'
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 2
        with pytest.raises(ValueError):
            mod('workflow_posting').cancel(c, r['id'], 'web:admin', 3, 'Tidak boleh dua kali')


def test_dispatch_customer_stock_guard_and_cancel(ledger, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        article(c, 'FG', 'product'); ready(c, 1, unit='pcs', opening='5')
        r = create(c, body('shipment', quantity='6', customer='Customer fixture'))
        with pytest.raises(ValueError, match='Stok'):
            mod('workflow_posting').finalize(c, r['id'], 'web:admin', 1)
        r = mod('workflow_store').revise(c, r['id'], body('shipment', quantity='4', customer='Customer fixture'), 'web:admin', 1, 'Koreksi muatan')
        mod('workflow_posting').finalize(c, r['id'], 'web:admin', 2)
        assert mod('inventory').balances(c)[0]['balance'] == '1'
        mod('workflow_posting').cancel(c, r['id'], 'web:admin', 3, 'Pengiriman dibatalkan')
        assert mod('inventory').balances(c)[0]['balance'] == '5'


@pytest.mark.parametrize('afal_kg', [None, '0', '1.5'])
def test_production_output_only_create_and_revise(ledger, afal_kg):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        product = article(c, 'FG', 'product')
        value = {'kind': 'production', 'day': '2026-09-19', 'afal_kg': afal_kg,
                 'lines': [{'article_id': product['id'], 'role': 'output', 'quantity': '8'}]}
        row = create(c, value)
        assert row['status'] == 'draft'
        assert [line['role'] for line in row['payload']['lines']] == ['output']
        assert row['payload']['afal_kg'] == afal_kg
        revised = mod('workflow_store').revise(c, row['id'], {**value, 'notes': 'Hasil saja'}, 'web:admin', 1, 'Koreksi catatan')
        assert revised['status'] == 'draft' and revised['version'] == 2
        assert revised['payload']['lines'] == row['payload']['lines']
        assert revised['payload']['notes'] == 'Hasil saja'
        assert revised['payload']['afal_kg'] == afal_kg
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 0


def test_production_can_remove_optional_material_on_revision(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        raw = article(c)
        product = article(c, 'FG', 'product')
        output = {'article_id': product['id'], 'role': 'output', 'quantity': '8'}
        value = {'kind': 'production', 'day': '2026-09-19',
                 'lines': [output, {'article_id': raw['id'], 'role': 'material', 'quantity': '10'}]}
        row = create(c, value)
        revised = mod('workflow_store').revise(c, row['id'], {**value, 'lines': [output]}, 'web:admin', 1, 'Catat hasil saja')
        assert revised['version'] == 2 and revised['status'] == 'draft'
        assert [line['role'] for line in revised['payload']['lines']] == ['output']
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 0


@pytest.mark.parametrize('roles', [('material',), ('additional',), ('afal',), ('material', 'afal')])
def test_production_without_output_rejected_on_create_and_revise(ledger, roles):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        product = article(c, 'FG', 'product')
        raw = article(c)
        scrap = article(c, 'SCRAP', 'afal')
        ids = {'material': raw['id'], 'additional': raw['id'], 'afal': scrap['id']}
        value = {'kind': 'production', 'day': '2026-09-19',
                 'lines': [{'article_id': product['id'], 'role': 'output', 'quantity': '8'},
                           {'article_id': raw['id'], 'role': 'material', 'quantity': '10'}]}
        row = create(c, value)
        invalid = {**value, 'lines': [{'article_id': ids[role], 'role': role, 'quantity': '1'} for role in roles]}
        with pytest.raises(ValueError, match='Produksi memerlukan hasil produksi\\.'):
            create(c, invalid, key='no-output-request-001')
        with pytest.raises(ValueError, match='Produksi memerlukan hasil produksi\\.'):
            mod('workflow_store').revise(c, row['id'], invalid, 'web:admin', 1, 'Hapus hasil terlarang')
        assert mod('workflow_store').get(c, row['id']) == row
        assert c.execute('SELECT COUNT(*) FROM workflow_documents').fetchone()[0] == 1


@pytest.mark.parametrize('role', ['material', 'additional'])
@pytest.mark.parametrize('quantity', [None, '0', '-1'])
def test_optional_material_still_requires_positive_quantity(ledger, role, quantity):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        raw = article(c)
        product = article(c, 'FG', 'product')
        value = {'kind': 'production', 'day': '2026-09-19',
                 'lines': [{'article_id': product['id'], 'role': 'output', 'quantity': '8'},
                           {'article_id': raw['id'], 'role': role, 'quantity': quantity}]}
        with pytest.raises(ValueError):
            create(c, value)
        assert c.execute('SELECT COUNT(*) FROM workflow_documents').fetchone()[0] == 0


@pytest.mark.parametrize('material_role', [None, 'material', 'additional'])
def test_production_posting_links_only_output_and_consumes_optional_material(ledger, monkeypatch, material_role):
    from test_production_accumulation import fixture
    from app import production_goods as goods, production_entries as entries
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')  # Temporary test DB only.
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        day, _, schedule, _ = fixture(c)
        product = goods.save(c, None, 'Output only fixture', 'product', 'web:admin', unit='kg')
        ready(c, product['id'], factor='1000', output_id=product['production_item_id'])
        lines = [{'article_id': product['id'], 'role': 'output', 'quantity': '8', 'unit': 'kg'}]
        expected = {product['id']: '8'}
        if material_role:
            raw = article(c)
            ready(c, raw['id'], opening='100')
            lines.append({'article_id': raw['id'], 'role': material_role, 'quantity': '10', 'unit': 'kg'})
            expected[raw['id']] = '-10'
        row = create(c, {'kind': 'production', 'day': day, 'operator_id': 1,
                         'schedule_id': schedule['id'], 'shift_number': 1, 'lines': lines})
        posted = mod('workflow_posting').finalize(c, row['id'], 'web:admin', 1)
        assert posted['status'] == 'posted'
        assert dict(c.execute('SELECT article_id,quantity FROM workflow_movements')) == expected
        balances = {r['id']: r['balance'] for r in mod('inventory').balances(c)}
        assert balances[product['id']] == '8'
        if material_role:
            assert balances[raw['id']] == '90'
        entry = entries.get(c, posted['linked_entry_id'])
        assert entry['grams'] == 8000
        assert [(i['item_id'], i['grams']) for i in entry['items']] == [(product['production_item_id'], 8000)]
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 1


        monkeypatch.setenv('SHELLY_PRODUCTION_STOCK_AUTO', 'true')
        second = create(c, {'kind': 'production', 'day': day, 'operator_id': 1,
                            'schedule_id': schedule['id'], 'shift_number': 1, 'lines': lines,
                            'notes': 'Batch manual kedua'}, 'manual-batch-auto-guard')
        posted_second = mod('workflow_posting').finalize(c, second['id'], 'web:admin', 1)
        assert posted_second['linked_entry_id'] is not None
        assert c.execute('SELECT COUNT(*) FROM workflow_documents').fetchone()[0] == 2


def test_failure_rolls_back_everything(ledger):
    with pytest.raises(RuntimeError):
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            article(c); create(c)
            raise RuntimeError('injected failure')
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM workflow_articles').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM workflow_documents').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM workflow_audit').fetchone()[0] == 0


def test_list_paging_filters_preserve_all_matching_rows(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE'); article(c)
        for i in range(12):
            create(c, key=f'page-request-{i:04d}')
        result = mod('workflow_store').listing(c, kind='receipt', limit=10, offset=50)
        assert result['total'] == 12 and result['offset'] == 10 and len(result['rows']) == 2
        assert mod('workflow_store').listing(c, kind='shipment')['total'] == 0
        assert mod('workflow_store').listing(c, start_day='2026-09-20')['total'] == 0
