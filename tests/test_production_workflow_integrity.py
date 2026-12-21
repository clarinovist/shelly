"""Atomic materials/output/dispatch integration on isolated SQLite only."""
from concurrent.futures import ThreadPoolExecutor
import importlib

import pytest
from app import db, production, production_entries, production_items, production_shifts
from test_app import client
from test_production_accumulation import fixture
from test_production_workflow_store import ledger, article, body, create, mod, ready


def batch_fixture(c, mass=True):
    day, start, schedule, config = fixture(c)
    old_item = production_items.save_catalog(c, 'Output fixture', True)
    article(c, 'RAW'); article(c, 'RESULT', 'product'); article(c, 'SCRAP', 'afal')
    ready(c, 1, opening='100'); ready(c, 2, unit='kg' if mass else 'pcs', factor='1000' if mass else None, output_id=old_item['id'] if mass else None); ready(c, 3)
    value = body('production', day=day, operator_id=1, schedule_id=schedule['id'], shift_number=1, lines=[
        {'article_id': 1, 'role': 'material', 'quantity': '10'},
        {'article_id': 2, 'role': 'output', 'quantity': '8'},
        {'article_id': 3, 'role': 'afal', 'quantity': '1'},
    ])
    return day, config, value


def test_batch_links_mass_once_and_protects_legacy_edit(ledger, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        day, cfg, value = batch_fixture(c)
        r = create(c, value)
        post = mod('workflow_posting').finalize(c, r['id'], 'web:admin', 1)
        assert post['linked_entry_id'] is not None
        assert create(c, value)['linked_entry_id'] == post['linked_entry_id']
        r2 = create(c, value, 'second-batch-0001')
        mod('workflow_posting').finalize(c, r2['id'], 'web:admin', 1)
        report = production_shifts.report(c, day, cfg, include_legacy=False)['rows'][0]
        assert report['kg'] == 16 and report['kwh'] == 80
        with pytest.raises(production.ProductionError, match='workflow'):
            production_entries.revise(c, post['linked_entry_id'], 1, 'web:admin', 1, 'Koreksi terlarang')
        mod('workflow_posting').cancel(c, r['id'], 'web:admin', 2, 'Batalkan batch pertama')
        report = production_shifts.report(c, day, cfg, include_legacy=False)['rows'][0]
        assert report['kg'] == 8 and report['kwh'] == 80
        balances = {r['code']: r['balance'] for r in mod('inventory').balances(c)}
        assert balances == {'RAW': '90', 'RESULT': '8', 'SCRAP': '1'}


def test_nonmass_output_is_never_inferred_as_kg(ledger, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        _, _, value = batch_fixture(c, mass=False)
        r = create(c, value)
        assert mod('workflow_posting').finalize(c, r['id'], 'web:admin', 1)['linked_entry_id'] is None
        assert mod('workflow_store').summary(c)['unlinked_production'] == 1
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 0


def test_cannot_cancel_batch_after_customer_dispatch(ledger, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        _, _, value = batch_fixture(c)
        r = create(c, value); post = mod('workflow_posting').finalize(c, r['id'], 'web:admin', 1)
        outgoing = create(c, body('shipment', article_id=2, quantity='7', customer='Customer fixture'), 'shipment-key-0001')
        mod('workflow_posting').finalize(c, outgoing['id'], 'web:admin', 1)
        before = c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0]
        with pytest.raises(ValueError, match='terpakai'):
            mod('workflow_posting').cancel(c, r['id'], 'web:admin', 2, 'Tidak boleh negatif')
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == before
        assert production_entries.get(c, post['linked_entry_id'])['status'] == 'active'


def test_injected_post_failure_rolls_back_mass_stock_and_audit(ledger, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        _, _, value = batch_fixture(c)
        r = create(c, value)
        monkeypatch.setattr(mod('workflow_store'), 'transition', lambda *a: (_ for _ in ()).throw(RuntimeError('failure')))
        with pytest.raises(RuntimeError):
            mod('workflow_posting').finalize(c, r['id'], 'web:admin', 1)
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 0
        assert mod('workflow_store').get(c, r['id'])['status'] == 'draft'


def test_concurrent_requests_and_dispatch_do_not_oversell(ledger, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE'); article(c, 'FG', 'product'); ready(c, 1, unit='pcs', opening='5')
    value = body('shipment', quantity='4', customer='Fixture')
    def submit(key):
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            r = create(c, value, key)
            try:
                if r['status'] == 'draft':
                    mod('workflow_posting').finalize(c, r['id'], 'web:admin', 1)
                return r['id']
            except ValueError:
                return None
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(submit, ['same-customer-key'] * 4))
        other = list(pool.map(submit, ['other-customer-1', 'other-customer-2']))
    assert len(set(ids)) == 1 and ids[0] is not None and other == [None, None]
    with db.connect() as c:
        assert mod('inventory').balances(c)[0]['balance'] == '1'
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 1
