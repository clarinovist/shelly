"""Warehouse shipments post immediately and exactly once; SQLite is pytest's temporary file."""
import importlib
from datetime import datetime
from decimal import Decimal

import pytest
from app import db, gudang, production_workflow_store as store
from app.energy import TZ
from gudang_support import GUDANG, balance, client, count, headers, ship, warehouse  # noqa: F401


def test_state_lists_only_active_articles_with_balance_and_readiness(client, headers, warehouse):
    with db.connect() as c:
        c.execute('UPDATE workflow_articles SET active=0 WHERE id=?', (warehouse.raw_1,))
    state = client.get(GUDANG + '/state').json()
    assert state['username'] == 'admin-gudang' and state['posting_enabled'] is True
    assert state['adjustments_ready'] is True
    assert state['today'] == datetime.now(TZ).date().isoformat()
    by_code = {a['code']: a for a in state['articles']}
    assert sorted(by_code) == ['FIN-A', 'FIN-B', 'FIN-C']
    assert by_code['FIN-A'] | {'id': 0} == {'id': 0, 'code': 'FIN-A', 'name': 'Pelet A', 'kind': 'product',
                                            'unit': 'kg', 'version': by_code['FIN-A']['version'],
                                            'balance': '20', 'ready': True}
    assert by_code['FIN-C']['balance'] is None and by_code['FIN-C']['ready'] is False


def test_shipment_reduces_stock_by_the_exact_decimal(client, headers, warehouse):
    response = ship(client, headers, warehouse.fin_a, '12.5', customer='Toko Maju', reference='SJ-001', notes='Pagi')
    assert response.status_code == 200, response.text
    document = response.json()
    assert (document['kind'], document['status'], document['version']) == ('shipment', 'posted', 2)
    assert document['reported_by'] == 'gudang:admin-gudang' and document['payload']['customer'] == 'Toko Maju'
    assert document['day'] == datetime.now(TZ).date().isoformat()
    with db.connect() as c:
        movement = c.execute('SELECT quantity,unit FROM workflow_movements WHERE document_id=?', (document['id'],)).fetchall()
        assert [(m['quantity'], m['unit']) for m in movement] == [('-12.5', 'kg')]
        reasons = [r['reason'] for r in c.execute('SELECT reason FROM workflow_audit WHERE document_id=? ORDER BY version', (document['id'],))]
    assert reasons == ['Draf baru', gudang.SHIPMENT_REASON]
    assert client.get(GUDANG + '/state').json()['articles'][0]['balance'] == '7.5'
    assert ship(client, headers, warehouse.fin_a, '7.499999', key='gudang:ship-request-0002').status_code == 200
    assert Decimal(client.get(GUDANG + '/state').json()['articles'][0]['balance']) == Decimal('0.000001')


def test_insufficient_stock_stores_nothing(client, headers, warehouse):
    response = ship(client, headers, warehouse.fin_a, '20.000001')
    assert response.status_code == 409 and 'tidak cukup' in response.text
    assert (count('workflow_documents'), count('workflow_audit'), count('workflow_movements')) == (0, 0, 0)
    assert balance(client, warehouse.fin_a) == '20'


def test_multi_line_shipment_is_atomic(client, headers, warehouse):
    body = {'request_key': 'gudang:multi-line-0001', 'lines': [
        {'article_id': warehouse.fin_a, 'quantity': '5'}, {'article_id': warehouse.fin_b, 'quantity': '6'}]}
    assert client.post(GUDANG + '/shipments', headers=headers, json=body).status_code == 409
    assert (count('workflow_documents'), count('workflow_audit'), count('workflow_movements')) == (0, 0, 0)
    body['lines'][1]['quantity'] = '5'
    assert client.post(GUDANG + '/shipments', headers=headers, json=body).status_code == 200
    assert (balance(client, warehouse.fin_a), balance(client, warehouse.fin_b)) == ('15', '0')
    assert count('workflow_movements') == 2


@pytest.mark.parametrize('target,message', [('raw_1', 'tidak sesuai'), ('fin_c', 'saldo awal')])
def test_only_finished_reconciled_goods_can_be_shipped(client, headers, warehouse, target, message):
    response = ship(client, headers, getattr(warehouse, target), '1')
    assert response.status_code == 409 and message in response.text
    assert count('workflow_documents') == 0 and count('workflow_movements') == 0


def test_inactive_article_cannot_be_shipped(client, headers, warehouse):
    with db.connect() as c:
        c.execute('UPDATE workflow_articles SET active=0 WHERE id=?', (warehouse.fin_a,))
    assert ship(client, headers, warehouse.fin_a, '1').status_code == 409
    assert count('workflow_documents') == 0


def test_retry_returns_the_first_document_even_after_the_day_changes(client, headers, warehouse, monkeypatch):
    first = ship(client, headers, warehouse.fin_a, '4').json()
    assert ship(client, headers, warehouse.fin_a, '4').json()['id'] == first['id']
    monkeypatch.setattr(gudang, 'clock', lambda: datetime.now(TZ).timestamp() + 2 * 86400)
    late = ship(client, headers, warehouse.fin_a, '4')
    assert late.status_code == 200 and late.json()['id'] == first['id'] and late.json()['day'] == first['day']
    assert (count('workflow_documents'), count('workflow_movements'), count('workflow_audit')) == (1, 1, 2)
    assert balance(client, warehouse.fin_a) == '16'
    changed = ship(client, headers, warehouse.fin_a, '5')
    assert changed.status_code == 409
    assert (count('workflow_documents'), count('workflow_movements')) == (1, 1)


def test_retry_after_admin_cancelled_it_does_not_post_again(client, headers, warehouse, monkeypatch):
    first = ship(client, headers, warehouse.fin_a, '4').json()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        from app import production_workflow_posting as posting
        posting.cancel(c, first['id'], 'web:admin', 2, 'Salah input kiriman')
    assert ship(client, headers, warehouse.fin_a, '4').json()['status'] == 'cancelled'
    assert count('workflow_movements') == 2 and balance(client, warehouse.fin_a) == '20'


def test_request_key_of_another_channel_is_never_adopted(client, headers, warehouse):
    key = 'gudang:shared-key-000001'
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        foreign = store.create(c, {'kind': 'shipment', 'day': '2026-09-19', 'lines': [
            {'article_id': warehouse.fin_a, 'role': 'output', 'quantity': '2'}]}, 'web:admin', key)
    response = ship(client, headers, warehouse.fin_a, '2', key=key)
    assert response.status_code == 200 and response.json()['id'] != foreign['id']
    assert response.json()['reported_by'] == 'gudang:admin-gudang'
    with db.connect() as c:
        assert store.get(c, foreign['id'])['status'] == 'draft'
    assert count('workflow_documents') == 2 and count('workflow_movements') == 1


def test_posting_flag_off_returns_409_and_stores_nothing(client, headers, warehouse, monkeypatch):
    monkeypatch.setenv('SHELLY_GUDANG_POSTING', 'false')
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')  # The dashboard flag must not open the warehouse ledger.
    response = ship(client, headers, warehouse.fin_a, '1')
    assert response.status_code == 409 and response.json()['detail'] == gudang.DISABLED
    assert (count('workflow_documents'), count('workflow_audit'), count('workflow_movements')) == (0, 0, 0)
    assert client.get(GUDANG + '/state').json()['posting_enabled'] is False


def test_gudang_flag_does_not_enable_dashboard_posting(client, headers, warehouse):
    from app import production_workflow_posting as posting
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        draft = store.create(c, {'kind': 'shipment', 'day': '2026-09-19', 'lines': [
            {'article_id': warehouse.fin_a, 'role': 'output', 'quantity': '1'}]}, 'web:admin', 'dashboard-draft-0001')
        with pytest.raises(ValueError, match='belum diaktifkan'):
            posting.finalize(c, draft['id'], 'web:admin', 1)


@pytest.mark.parametrize('change', [
    {'request_key': 'kiosk:wrong-prefix-0001'}, {'request_key': 'gudang:short'},
    {'lines': []}, {'lines': [{'article_id': 1, 'quantity': '0'}]}, {'lines': [{'article_id': 1, 'quantity': '-1'}]},
    {'lines': [{'article_id': 1, 'quantity': '1e3'}]}, {'lines': [{'article_id': 1, 'quantity': '1'}] * 2},
    {'lines': [{'article_id': i, 'quantity': '1'} for i in range(1, 22)]},
    {'customer': 'a' * 121}, {'customer': 'dua\nbaris'}, {'day': '2026-09-19'}, {'status': 'posted'},
])
def test_shipment_payload_is_strict(client, headers, warehouse, change):
    body = {'request_key': 'gudang:strict-payload-01', 'lines': [{'article_id': warehouse.fin_a, 'quantity': '1'}]} | change
    assert client.post(GUDANG + '/shipments', headers=headers, json=body).status_code == 422
    assert count('workflow_documents') == 0


def test_document_day_comes_from_the_server_clock(client, headers, warehouse, monkeypatch):
    fixed = datetime(2026, 3, 4, 23, 30, tzinfo=TZ).timestamp()
    monkeypatch.setattr(gudang, 'clock', lambda: fixed)
    assert ship(client, headers, warehouse.fin_a, '1').json()['day'] == '2026-03-04'
    monkeypatch.setattr(gudang, 'clock', lambda: datetime(2025, 6, 1, 12, tzinfo=TZ).timestamp())
    before_opening = ship(client, headers, warehouse.fin_a, '1', key='gudang:ship-request-0002')
    assert before_opening.status_code == 409 and 'saldo awal' in before_opening.text
    assert count('workflow_documents') == 1


def test_write_rate_limit(client, headers, warehouse, monkeypatch):
    module = importlib.import_module('app.production_workflow_api')
    module.limiter.clear()
    monkeypatch.setattr(module, 'WRITE_LIMIT', 2)
    codes = [ship(client, headers, warehouse.fin_a, '1', key=f'gudang:rate-limit-{n:04d}').status_code for n in range(3)]
    module.limiter.clear()
    assert codes == [200, 200, 429]
