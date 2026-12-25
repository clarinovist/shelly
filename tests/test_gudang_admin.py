"""Admin-side view of warehouse documents: cancellation, history, dashboard readers; temporary SQLite only."""
import csv
import io

import pytest
from app import db
from gudang_support import (GUDANG, WORKFLOW, adjust, balance, client, count, gudang_login, headers, ship,  # noqa: F401
                            warehouse)
from test_app import login

BOM = chr(0xFEFF)


def cancel(client, admin, document, reason='Salah catat dari gudang'):
    return client.post(f'{WORKFLOW}/documents/{document["id"]}/cancel', headers=admin,
                       json={'expected_version': document['version'], 'reason': reason})


@pytest.fixture
def admin(client, warehouse):
    return login(client, 'admin')


def test_admin_cancels_a_warehouse_shipment_and_stock_returns(client, headers, admin, warehouse):
    document = ship(client, headers, warehouse.fin_a, '12.5').json()
    assert balance(client, warehouse.fin_a) == '7.5'
    response = cancel(client, admin, document)
    assert response.status_code == 200 and response.json()['status'] == 'cancelled'
    assert balance(client, warehouse.fin_a) == '20'
    assert client.get(f'{GUDANG}/history').json()['rows'][0]['status'] == 'cancelled'


@pytest.mark.parametrize('counted,expected', [('30', '20'), ('4', '20')])
def test_admin_cancels_positive_and_negative_adjustments(client, headers, admin, warehouse, counted, expected):
    document = adjust(client, headers, warehouse.fin_a, '20', counted).json()
    assert balance(client, warehouse.fin_a) == counted
    response = cancel(client, admin, document)
    assert response.status_code == 200, response.text
    assert balance(client, warehouse.fin_a) == expected
    with db.connect() as c:
        quantities = [r['quantity'] for r in c.execute('SELECT quantity FROM workflow_movements ORDER BY id')]
    assert quantities == [str(int(counted) - 20), str(20 - int(counted))]


def test_positive_adjustment_cannot_be_cancelled_once_its_stock_was_shipped(client, headers, admin, warehouse):
    document = adjust(client, headers, warehouse.fin_a, '20', '30').json()
    assert ship(client, headers, warehouse.fin_a, '28').status_code == 200
    response = cancel(client, admin, document)
    assert response.status_code == 409 and 'terpakai' in response.text
    assert balance(client, warehouse.fin_a) == '2' and count('workflow_movements') == 2


def test_admin_can_reverse_a_warehouse_document_after_the_emergency_stop(client, headers, admin, warehouse, monkeypatch):
    document = ship(client, headers, warehouse.fin_a, '1').json()
    monkeypatch.setenv('SHELLY_GUDANG_POSTING', 'false')
    monkeypatch.delenv('SHELLY_WORKFLOW_POSTING', raising=False)
    blocked = ship(client, headers, warehouse.fin_a, '1', request_key='gudang:after-stop-000001')
    assert blocked.status_code == 409
    assert cancel(client, admin, document).status_code == 200


def test_gudang_flag_does_not_unlock_cancelling_dashboard_documents(client, admin, warehouse, monkeypatch):
    from app import production_workflow_posting as posting, production_workflow_store as store
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        draft = store.create(c, {'kind': 'shipment', 'day': '2026-09-19', 'lines': [
            {'article_id': warehouse.fin_a, 'role': 'output', 'quantity': '1'}]}, 'web:admin', 'dashboard-doc-000001')
        posted = posting.finalize(c, draft['id'], 'web:admin', 1)
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'false')
    response = cancel(client, admin, posted)
    assert response.status_code == 409 and 'Pembukuan stok' in response.text


def test_warehouse_app_has_no_cancel_or_edit_endpoint(client, headers, warehouse):
    document = ship(client, headers, warehouse.fin_a, '1').json()
    for method, path in (('POST', f'/documents/{document["id"]}/cancel'), ('PUT', f'/documents/{document["id"]}'),
                         ('DELETE', f'/documents/{document["id"]}'), ('POST', f'/documents/{document["id"]}/post')):
        assert client.request(method, GUDANG + path, headers=headers, json={}).status_code in (404, 405)


def test_dashboard_readers_handle_adjustment_documents(client, headers, admin, warehouse):
    adjust(client, headers, warehouse.fin_a, '20', '15')
    ship(client, headers, warehouse.fin_b, '2')
    listing = client.get(f'{WORKFLOW}/documents?kind=adjustment').json()
    assert [row['kind'] for row in listing['rows']] == ['adjustment'] and listing['total'] == 1
    assert client.get(f'{WORKFLOW}/documents').json()['total'] == 2
    assert client.get(f'{WORKFLOW}/documents?kind=other').status_code == 422
    assert client.get(f'{WORKFLOW}/status').json()['summary']['total'] == 2
    rows = list(csv.reader(io.StringIO(client.get(f'{WORKFLOW}/export?kind=adjustment').text.lstrip(BOM))))
    assert rows[1][2] == 'adjustment' and rows[1][8] == 'adjustment' and rows[1][9] == '-5'
    assert client.get(f'{WORKFLOW}/export').status_code == 200
    recap = client.get(f'{WORKFLOW}/recap')
    assert recap.status_code == 200 and recap.json()['total'] == 0 and recap.json()['totals'] == []
    assert client.get(f'{WORKFLOW}/recap?kind=adjustment').status_code == 422


def test_adjustments_are_never_drafts_or_editable_from_the_dashboard(client, headers, admin, warehouse):
    document = adjust(client, headers, warehouse.fin_a, '20', '15').json()
    body = {'kind': 'adjustment', 'day': document['day'], 'lines': [
        {'article_id': warehouse.fin_a, 'role': 'material', 'quantity': '1'}]}
    assert client.post(f'{WORKFLOW}/documents', headers=admin, json={'request_key': 'dashboard-adjust-001', 'document': body}).status_code == 422
    revise = {'expected_version': 1, 'reason': 'Coba ubah dokumen', 'document': {**body, 'kind': 'shipment', 'lines': [
        {'article_id': warehouse.fin_a, 'role': 'output', 'quantity': '1'}]}}
    assert client.put(f'{WORKFLOW}/documents/{document["id"]}', headers=admin, json=revise).status_code == 409
    assert client.post(f'{WORKFLOW}/documents/{document["id"]}/post', headers=admin, json={'expected_version': 1}).status_code == 409
    assert balance(client, warehouse.fin_a) == '15' and count('workflow_movements') == 1


def test_history_and_recent_show_only_warehouse_documents_newest_first(client, headers, admin, warehouse):
    from app import production_workflow_store as store
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        store.create(c, {'kind': 'receipt', 'day': '2026-09-19', 'lines': [
            {'article_id': warehouse.raw_1, 'role': 'material', 'quantity': '1'}]}, 'web:admin', 'dashboard-receipt-0001')
    first = ship(client, headers, warehouse.fin_a, '1').json()
    second = adjust(client, headers, warehouse.fin_a, '19', '30').json()
    history = client.get(f'{GUDANG}/history').json()
    assert [row['id'] for row in history['rows']] == [second['id'], first['id']] and history['total'] == 2
    assert all(row['reported_by'].startswith('gudang:') for row in history['rows'])
    assert [r['kind'] for r in client.get(f'{GUDANG}/history?kind=shipment').json()['rows']] == ['shipment']
    assert client.get(f'{GUDANG}/history?kind=adjustment').json()['total'] == 1
    receipts = client.get(f'{GUDANG}/history?kind=receipt')  # The dashboard receipt above is not a warehouse document.
    assert receipts.status_code == 200 and receipts.json()['total'] == 0
    assert client.get(f'{GUDANG}/history?kind=production').status_code == 422
    assert client.get(f'{GUDANG}/history?limit=1&offset=1').json()['rows'][0]['id'] == first['id']
    assert len(client.get(f'{GUDANG}/recent?limit=1').json()['rows']) == 1
    assert client.get(f'{GUDANG}/recent').json()['rows'][0]['id'] == second['id']
    assert client.get(f'{GUDANG}/recent?limit=11').status_code == 422 and client.get(f'{GUDANG}/recent?limit=0').status_code == 422


def test_movement_history_matches_the_dashboard_endpoint(client, headers, admin, warehouse):
    ship(client, headers, warehouse.fin_a, '2')
    adjust(client, headers, warehouse.fin_a, '18', '25')
    mine = client.get(f'{GUDANG}/stock/{warehouse.fin_a}/movements?limit=1').json()
    assert mine == client.get(f'{WORKFLOW}/stock/{warehouse.fin_a}/movements?limit=1').json()
    assert mine['total'] == 2 and mine['rows'][0]['kind'] == 'adjustment' and mine['rows'][0]['quantity'] == '7'
    assert client.get(f'{GUDANG}/stock/{warehouse.fin_a}/movements?limit=101').status_code == 422


def test_stock_listing_leaves_out_copies_of_production_reports(client, headers, admin, warehouse):
    from app import production_workflow_store as store
    adjust(client, headers, warehouse.fin_a, '20', '15')
    ship(client, headers, warehouse.fin_b, '2')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        store.create(c, {'kind': 'production', 'day': '2026-09-19', 'shift_number': 1, 'lines': [
            {'article_id': warehouse.fin_a, 'role': 'output', 'quantity': '7'}]}, 'web:admin', 'production-copy-0001')
    assert client.get(f'{WORKFLOW}/documents').json()['total'] == 3
    listing = client.get(f'{WORKFLOW}/documents?kind=stock').json()
    assert listing['total'] == 2 and {r['kind'] for r in listing['rows']} == {'adjustment', 'shipment'}
    exported = list(csv.reader(io.StringIO(client.get(f'{WORKFLOW}/export?kind=stock').text.lstrip(BOM))))
    assert {r[2] for r in exported[1:]} == {'adjustment', 'shipment'}
    one = client.get(f'{WORKFLOW}/documents?kind=stock&product_id={warehouse.fin_a}').json()
    assert [r['kind'] for r in one['rows']] == ['adjustment']  # filter barang juga menemukan penyesuaian
    assert client.get(f'{WORKFLOW}/recap?kind=stock').status_code == 422
