"""Warehouse goods receipts post immediately and exactly once; SQLite is pytest's temporary file."""
from datetime import datetime
from decimal import Decimal

import pytest
from app import db, gudang, production_inventory as inventory, production_openings as openings, security
from app import production_workflow_store as store
from app.energy import TZ
from gudang_support import GUDANG, ORIGIN, OPENING_DAY, WORKFLOW, balance, client, count, headers, receive, ship, warehouse  # noqa: F401
from test_app import login

NOTHING = (0, 0, 0)


def stored():
    return (count('workflow_documents'), count('workflow_audit'), count('workflow_movements'))


def add_material(code, unit='kg', opening='3'):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row = inventory.save_article(c, code, 'Bahan ' + code, 'material', 'web:admin', unit=unit)
        if opening:
            openings.save(c, row['id'], row['version'], OPENING_DAY, opening, 'web:admin', 'Saldo awal uji')
        c.commit()
        return row['id']


def test_receipt_raises_raw_material_stock_by_the_exact_decimal(client, headers, warehouse):
    response = receive(client, headers, warehouse.raw_1, '12.5', reference='SJ-009', notes='Truk pagi')
    assert response.status_code == 200, response.text
    document = response.json()
    assert (document['kind'], document['status'], document['version']) == ('receipt', 'posted', 2)
    assert document['reported_by'] == 'gudang:admin-gudang'
    assert (document['payload']['reference'], document['payload']['notes']) == ('SJ-009', 'Truk pagi')
    assert [line['role'] for line in document['payload']['lines']] == ['material']
    assert document['day'] == datetime.now(TZ).date().isoformat()
    with db.connect() as c:
        movements = c.execute('SELECT quantity,unit FROM workflow_movements WHERE document_id=?', (document['id'],)).fetchall()
        reasons = [r['reason'] for r in c.execute('SELECT reason FROM workflow_audit WHERE document_id=? ORDER BY version', (document['id'],))]
    assert [(m['quantity'], m['unit']) for m in movements] == [('12.5', 'kg')]
    assert reasons == ['Draf baru', gudang.RECEIPT_REASON] and gudang.RECEIPT_REASON == 'Barang masuk dari aplikasi gudang'
    assert balance(client, warehouse.raw_1) == '20.5'
    assert receive(client, headers, warehouse.raw_1, '0.000001', key='gudang:receive-request-002').status_code == 200
    assert Decimal(balance(client, warehouse.raw_1)) == Decimal('20.500001')


def test_multi_line_receipt_adds_every_line_in_one_document(client, headers, warehouse):
    second = add_material('RAW-2')
    body = {'request_key': 'gudang:receive-multi-001', 'lines': [
        {'article_id': warehouse.raw_1, 'quantity': '2'}, {'article_id': second, 'quantity': '1.25'}]}
    response = client.post(GUDANG + '/receipts', headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert (balance(client, warehouse.raw_1), balance(client, second)) == ('10', '4.25')
    assert (count('workflow_documents'), count('workflow_movements')) == (1, 2)


@pytest.mark.parametrize('unit,opening,label', [('kg', None, 'saldo awal'), (None, None, 'satuan')])
def test_receipt_line_that_is_not_ready_rolls_the_whole_document_back(client, headers, warehouse, unit, opening, label):
    unready = add_material('RAW-9', unit=unit, opening=opening)
    body = {'request_key': 'gudang:receive-atomic-01', 'lines': [
        {'article_id': warehouse.raw_1, 'quantity': '5'}, {'article_id': unready, 'quantity': '1'}]}
    response = client.post(GUDANG + '/receipts', headers=headers, json=body)
    assert response.status_code == 409, label
    assert stored() == NOTHING
    assert balance(client, warehouse.raw_1) == '8'


@pytest.mark.parametrize('target', ['fin_a', 'fin_c'])
def test_finished_goods_cannot_be_received(client, headers, warehouse, target):
    response = receive(client, headers, getattr(warehouse, target), '1')
    assert response.status_code == 409 and 'tidak sesuai' in response.text
    assert stored() == NOTHING


def test_raw_material_is_still_refused_by_shipments(client, headers, warehouse):
    response = ship(client, headers, warehouse.raw_1, '1')
    assert response.status_code == 409 and 'tidak sesuai' in response.text
    assert stored() == NOTHING and balance(client, warehouse.raw_1) == '8'


def test_inactive_material_cannot_be_received(client, headers, warehouse):
    with db.connect() as c:
        c.execute('UPDATE workflow_articles SET active=0 WHERE id=?', (warehouse.raw_1,))
    assert receive(client, headers, warehouse.raw_1, '1').status_code == 409
    assert stored() == NOTHING


def test_retry_returns_the_first_document_even_after_the_day_changes(client, headers, warehouse, monkeypatch):
    first = receive(client, headers, warehouse.raw_1, '4').json()
    assert receive(client, headers, warehouse.raw_1, '4').json()['id'] == first['id']
    monkeypatch.setattr(gudang, 'clock', lambda: datetime.now(TZ).timestamp() + 2 * 86400)
    late = receive(client, headers, warehouse.raw_1, '4')
    assert late.status_code == 200 and late.json()['id'] == first['id'] and late.json()['day'] == first['day']
    assert stored() == (1, 2, 1)
    assert balance(client, warehouse.raw_1) == '12'
    changed = receive(client, headers, warehouse.raw_1, '5')
    assert changed.status_code == 409
    assert (count('workflow_documents'), count('workflow_movements')) == (1, 1)
    assert receive(client, headers, warehouse.raw_1, '4', reference='SJ-1').status_code == 409
    assert balance(client, warehouse.raw_1) == '12'


def test_a_request_key_cannot_move_between_receipts_and_shipments(client, headers, warehouse):
    key = 'gudang:shared-key-000002'
    assert receive(client, headers, warehouse.raw_1, '1', key=key).status_code == 200
    assert ship(client, headers, warehouse.fin_a, '1', key=key).status_code == 409
    other = 'gudang:shared-key-000003'
    assert ship(client, headers, warehouse.fin_a, '1', key=other).status_code == 200
    assert receive(client, headers, warehouse.raw_1, '1', key=other).status_code == 409
    assert (count('workflow_documents'), count('workflow_movements')) == (2, 2)
    assert (balance(client, warehouse.raw_1), balance(client, warehouse.fin_a)) == ('9', '19')


def test_retry_after_admin_cancelled_it_does_not_post_again(client, headers, warehouse):
    first = receive(client, headers, warehouse.raw_1, '4').json()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        from app import production_workflow_posting as posting
        posting.cancel(c, first['id'], 'web:admin', 2, 'Salah input barang masuk')
    assert receive(client, headers, warehouse.raw_1, '4').json()['status'] == 'cancelled'
    assert count('workflow_movements') == 2 and balance(client, warehouse.raw_1) == '8'


def test_request_key_of_another_channel_is_never_adopted(client, headers, warehouse):
    key = 'gudang:shared-key-000004'
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        foreign = store.create(c, {'kind': 'receipt', 'day': '2026-09-19', 'lines': [
            {'article_id': warehouse.raw_1, 'role': 'material', 'quantity': '2'}]}, 'web:admin', key)
    response = receive(client, headers, warehouse.raw_1, '2', key=key)
    assert response.status_code == 200 and response.json()['id'] != foreign['id']
    with db.connect() as c:
        assert store.get(c, foreign['id'])['status'] == 'draft'


def test_posting_flag_off_returns_409_and_stores_nothing(client, headers, warehouse, monkeypatch):
    monkeypatch.setenv('SHELLY_GUDANG_POSTING', 'false')
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    response = receive(client, headers, warehouse.raw_1, '1')
    assert response.status_code == 409 and response.json()['detail'] == gudang.DISABLED
    assert stored() == NOTHING
    assert client.get(GUDANG + '/state').json()['posting_enabled'] is False


def test_replay_is_also_refused_while_the_flag_is_off(client, headers, warehouse, monkeypatch):
    assert receive(client, headers, warehouse.raw_1, '1').status_code == 200
    monkeypatch.setenv('SHELLY_GUDANG_POSTING', 'false')
    assert receive(client, headers, warehouse.raw_1, '1').status_code == 409
    assert stored() == (1, 2, 1)


def test_receipt_cannot_predate_the_opening_balance(client, headers, warehouse, monkeypatch):
    monkeypatch.setattr(gudang, 'clock', lambda: datetime(2025, 6, 1, 12, tzinfo=TZ).timestamp())
    response = receive(client, headers, warehouse.raw_1, '1')
    assert response.status_code == 409 and 'saldo awal' in response.text
    assert stored() == NOTHING


@pytest.mark.parametrize('change', [
    {'request_key': 'kiosk:wrong-prefix-0001'}, {'request_key': 'gudang:short'},
    {'lines': []}, {'lines': [{'article_id': 1, 'quantity': '0'}]}, {'lines': [{'article_id': 1, 'quantity': '-1'}]},
    {'lines': [{'article_id': 1, 'quantity': '1e3'}]}, {'lines': [{'article_id': 1, 'quantity': '1'}] * 2},
    {'lines': [{'article_id': i, 'quantity': '1'} for i in range(1, 22)]},
    {'reference': 'a' * 81}, {'reference': 'dua\nbaris'}, {'notes': 'a' * 501},
    {'customer': 'Toko Maju'}, {'day': '2026-09-19'}, {'status': 'posted'}, {'role': 'output'},
])
def test_receipt_payload_is_strict(client, headers, warehouse, change):
    body = {'request_key': 'gudang:strict-payload-02', 'lines': [{'article_id': warehouse.raw_1, 'quantity': '1'}]} | change
    assert client.post(GUDANG + '/receipts', headers=headers, json=body).status_code == 422
    assert stored() == NOTHING


def test_history_lists_receipts_and_filters_by_kind(client, headers, warehouse):
    receipt = receive(client, headers, warehouse.raw_1, '2', reference='SJ-5').json()
    shipment = ship(client, headers, warehouse.fin_a, '1').json()
    only = client.get(GUDANG + '/history?kind=receipt').json()
    assert [row['id'] for row in only['rows']] == [receipt['id']] and only['total'] == 1
    assert only['rows'][0]['payload']['reference'] == 'SJ-5'
    assert [row['id'] for row in client.get(GUDANG + '/history').json()['rows']] == [shipment['id'], receipt['id']]
    assert [row['kind'] for row in client.get(GUDANG + '/recent').json()['rows']] == ['shipment', 'receipt']
    assert client.get(GUDANG + '/history?kind=production').status_code == 422
    movement = client.get(GUDANG + f'/stock/{warehouse.raw_1}/movements').json()['rows'][0]
    assert (movement['kind'], movement['quantity']) == ('receipt', '2')


def test_other_roles_and_anonymous_callers_cannot_post_receipts(client, headers, warehouse):
    body = {'request_key': 'gudang:receive-roles-01', 'lines': [{'article_id': warehouse.raw_1, 'quantity': '1'}]}
    token = client.cookies.get('shelly_gudang')
    plain = {'Origin': ORIGIN, 'Content-Type': 'application/json'}
    client.cookies.clear()
    assert client.post(GUDANG + '/receipts', headers=plain, json=body).status_code == 401
    login(client, 'admin')
    assert client.post(GUDANG + '/receipts', headers=plain, json=body).status_code == 401
    dashboard = client.cookies.get('shelly_session')
    client.cookies.clear()
    client.cookies.set('shelly_gudang', dashboard, domain='suryakita.biz.id', path='/shelly')
    assert client.post(GUDANG + '/receipts', headers=headers, json=body).status_code == 403
    client.cookies.clear()
    client.cookies.set('shelly_gudang', token, domain='suryakita.biz.id', path='/shelly')
    assert client.post(GUDANG + '/receipts', headers={**headers, 'X-CSRF-Token': 'forged'}, json=body).status_code == 403
    assert stored() == NOTHING


def test_first_raw_material_goes_from_dashboard_registration_to_a_received_truck(client, headers, warehouse):
    """Alur pertama kali: admin mendaftarkan bahan dan saldo awal 0, lalu gudang mencatat truk di hari yang sama."""
    from app import gudang
    today = gudang.today(gudang.clock())
    admin = login(client, 'admin')
    saved = client.post(f'{WORKFLOW}/articles', headers=admin, json={'name': 'Serbuk kayu', 'kind': 'material', 'unit': 'kg'})
    assert saved.status_code == 200, saved.text
    material = saved.json()
    assert receive(client, headers, material['id'], '8000').status_code == 409  # belum ada saldo awal
    opening = client.put(f'{WORKFLOW}/articles/{material["id"]}/opening', headers=admin, json={
        'expected_version': material['version'], 'day': today, 'quantity': '0', 'reason': 'Mulai catat bahan masuk'})
    assert opening.status_code == 200, opening.text
    first = receive(client, headers, material['id'], '8000', reference='Nota 12', notes='Pemasok A')
    assert first.status_code == 200, first.text
    assert receive(client, headers, material['id'], '6500.5', request_key='gudang:second-truck-0001').status_code == 200
    assert balance(client, material['id']) == '14500.5'
