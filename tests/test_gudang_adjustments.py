"""Reasoned stock adjustments are new movements; SQLite is pytest's temporary file."""
from datetime import datetime

import pytest
from app import db, gudang, production_inventory as inventory
from app.energy import TZ
from gudang_support import (GUDANG, adjust, adjustment_body, article_version, balance, client, count, headers, ship,  # noqa: F401
                            warehouse, warehouse_v1, gudang_login)


def movements(article_id):
    with db.connect() as c:
        return [(r['quantity'], r['reversal_of']) for r in c.execute(
            'SELECT quantity,reversal_of FROM workflow_movements WHERE article_id=? ORDER BY id', (article_id,))]


def test_count_above_balance_books_a_positive_movement(client, headers, warehouse):
    response = adjust(client, headers, warehouse.fin_a, '20', '25.25')
    assert response.status_code == 200, response.text
    document = response.json()
    assert (document['kind'], document['status'], document['version']) == ('adjustment', 'posted', 1)
    assert document['reported_by'] == 'gudang:admin-gudang'
    payload = document['payload']
    assert (payload['previous'], payload['counted'], payload['delta'], payload['reason']) == ('20', '25.25', '5.25', 'Hasil hitung fisik')
    line = payload['lines'][0]
    assert (line['role'], line['quantity'], line['unit'], line['code'], line['article_id']) == ('adjustment', '5.25', 'kg', 'FIN-A', warehouse.fin_a)
    assert payload['day'] == document['day'] == datetime.now(TZ).date().isoformat()
    assert (payload['reference'], payload['customer'], payload['notes']) == ('', '', '')
    assert movements(warehouse.fin_a) == [('5.25', None)] and balance(client, warehouse.fin_a) == '25.25'
    with db.connect() as c:
        audit = [dict(r) for r in c.execute('SELECT version,actor,reason FROM workflow_audit WHERE document_id=?', (document['id'],))]
    assert audit == [{'version': 1, 'actor': 'gudang:admin-gudang', 'reason': 'Hasil hitung fisik'}]


def test_count_below_balance_and_to_zero_book_negative_movements(client, headers, warehouse):
    assert adjust(client, headers, warehouse.fin_a, '20', '12.5').json()['payload']['delta'] == '-7.5'
    assert balance(client, warehouse.fin_a) == '12.5'
    zero = adjust(client, headers, warehouse.fin_a, '12.5', '0', key='gudang:adjust-request-0002')
    assert zero.status_code == 200 and zero.json()['payload']['delta'] == '-12.5'
    assert balance(client, warehouse.fin_a) == '0'
    assert movements(warehouse.fin_a) == [('-7.5', None), ('-12.5', None)]


def test_count_equal_to_balance_changes_nothing(client, headers, warehouse):
    response = adjust(client, headers, warehouse.fin_a, '20', '20.0')
    assert response.status_code == 409 and 'Tidak ada selisih' in response.text
    assert count('workflow_documents') == 0 and count('workflow_movements') == 0


@pytest.mark.parametrize('change', [
    {'counted': '-1'}, {'counted': 'abc'}, {'counted': '1e3'}, {'counted': '1.2345678'}, {'counted': ''},
    {'counted': '1.000.000'}, {'expected_balance': '-5'}, {'expected_balance': 'x'}, {'reason': 'abc'},
    {'reason': 'x' * 501}, {'request_key': 'adjust-no-prefix-0001'}, {'request_key': 'gudang:short'}, {'unknown': 1},
])
def test_adjustment_payload_is_strict(client, headers, warehouse, change):
    body = adjustment_body(warehouse.fin_a, '20', '25') | change
    assert client.post(GUDANG + '/adjustments', headers=headers, json=body).status_code == 422
    assert count('workflow_documents') == 0


@pytest.mark.parametrize('reason', ['     ', 'baris\nbaru ok'])
def test_blank_or_multiline_reason_is_refused(client, headers, warehouse, reason):
    response = adjust(client, headers, warehouse.fin_a, '20', '25', reason=reason)
    assert response.status_code == 409 and ('Alasan' in response.text or 'satu baris' in response.text)
    assert count('workflow_documents') == 0


def test_stale_article_version_and_stale_balance_are_refused(client, headers, warehouse):
    stale_version = article_version(warehouse.fin_a)
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        inventory.save_article(c, 'FIN-A', 'Pelet A baru', 'product', 'web:admin', warehouse.fin_a, stale_version)
    response = adjust(client, headers, warehouse.fin_a, '20', '25', expected_version=stale_version)
    assert response.status_code == 409 and 'Barang berubah' in response.text
    assert ship(client, headers, warehouse.fin_a, '1').status_code == 200
    stale_stock = adjust(client, headers, warehouse.fin_a, '20', '25', key='gudang:adjust-request-0002')
    assert stale_stock.status_code == 409 and gudang.STALE_STOCK in stale_stock.text
    assert count('workflow_documents') == 1 and movements(warehouse.fin_a) == [('-1', None)]


def make_inactive(c, ids):
    c.execute('UPDATE workflow_articles SET active=0 WHERE id=?', (ids.raw_1,))


def make_unit_only(c, ids):
    c.execute("UPDATE workflow_articles SET unit='kg',grams_per_unit='1000' WHERE id=?", (ids.fin_c,))


@pytest.mark.parametrize('setup,target,balance_text,message', [
    (make_inactive, 'raw_1', '8', 'nonaktif'),
    (None, 'fin_c', '0', 'Satuan barang belum'),
    (make_unit_only, 'fin_c', '0', 'Saldo awal belum'),
])
def test_unreconciled_or_inactive_article_cannot_be_adjusted(client, headers, warehouse, setup, target, balance_text, message):
    if setup:
        with db.connect() as c:
            setup(c, warehouse)
    response = adjust(client, headers, getattr(warehouse, target), balance_text, '3')
    assert response.status_code == 409 and message in response.text
    assert count('workflow_documents') == 0 and count('workflow_movements') == 0


def test_adjustment_cannot_precede_the_opening_day(client, headers, warehouse, monkeypatch):
    monkeypatch.setattr(gudang, 'clock', lambda: datetime(2025, 6, 1, 12, tzinfo=TZ).timestamp())
    response = adjust(client, headers, warehouse.fin_a, '20', '25')
    assert response.status_code == 409 and 'mendahului saldo awal' in response.text
    assert count('workflow_documents') == 0 and count('workflow_movements') == 0


def test_retry_after_success_returns_the_same_document_without_a_second_movement(client, headers, warehouse, monkeypatch):
    first = adjust(client, headers, warehouse.fin_a, '20', '25').json()
    assert balance(client, warehouse.fin_a) == '25'
    retry = adjust(client, headers, warehouse.fin_a, '20', '25')
    assert retry.status_code == 200 and retry.json()['id'] == first['id']
    monkeypatch.setattr(gudang, 'clock', lambda: datetime.now(TZ).timestamp() + 3 * 86400)
    assert adjust(client, headers, warehouse.fin_a, '20', '25').json()['id'] == first['id']
    assert count('workflow_documents') == 1 and movements(warehouse.fin_a) == [('5', None)]
    different = adjust(client, headers, warehouse.fin_a, '20', '26')
    assert different.status_code == 409 and 'berbeda' in different.text
    reasoned = adjust(client, headers, warehouse.fin_a, '20', '25', reason='Alasan lain sama sekali')
    assert reasoned.status_code == 409 and count('workflow_movements') == 1


def test_a_request_key_cannot_switch_between_shipment_and_adjustment(client, headers, warehouse):
    key = 'gudang:shared-key-000002'
    assert ship(client, headers, warehouse.fin_a, '1', key=key).status_code == 200
    assert adjust(client, headers, warehouse.fin_a, '19', '30', key=key).status_code == 409
    adjustment_key = 'gudang:shared-key-000003'
    assert adjust(client, headers, warehouse.fin_a, '19', '30', key=adjustment_key).status_code == 200
    assert ship(client, headers, warehouse.fin_a, '1', key=adjustment_key).status_code == 409
    assert count('workflow_documents') == 2 and count('workflow_movements') == 2


def test_flag_off_returns_409_and_stores_nothing(client, headers, warehouse, monkeypatch):
    monkeypatch.setenv('SHELLY_GUDANG_POSTING', 'false')
    response = adjust(client, headers, warehouse.fin_a, '20', '25')
    assert response.status_code == 409 and response.json()['detail'] == gudang.DISABLED
    assert (count('workflow_documents'), count('workflow_audit'), count('workflow_movements')) == (0, 0, 0)


def test_v1_storage_refuses_adjustments_but_still_serves_state_and_shipments(client, monkeypatch, warehouse_v1):
    _, headers = gudang_login(client)
    state = client.get(GUDANG + '/state').json()
    assert state['adjustments_ready'] is False and state['articles'][0]['balance'] == '20'
    response = adjust(client, headers, warehouse_v1.fin_a, '20', '25')
    assert response.status_code == 503 and 'migrasi' in response.json()['detail']
    assert count('workflow_documents') == 0
    assert ship(client, headers, warehouse_v1.fin_a, '5').status_code == 200
    assert balance(client, warehouse_v1.fin_a) == '15'
    monkeypatch.setenv('SHELLY_GUDANG_POSTING', 'false')  # The flag answer wins over storage readiness.
    assert adjust(client, headers, warehouse_v1.fin_a, '15', '25').status_code == 409


def test_ledger_is_append_only_across_every_warehouse_and_admin_operation(client, headers, warehouse):
    from app import production_workflow_posting as posting
    with db.connect() as c:
        c.executescript('''
            CREATE TRIGGER freeze_movement_update BEFORE UPDATE ON workflow_movements BEGIN SELECT RAISE(ABORT,'movement updated'); END;
            CREATE TRIGGER freeze_movement_delete BEFORE DELETE ON workflow_movements BEGIN SELECT RAISE(ABORT,'movement deleted'); END;
            CREATE TRIGGER freeze_opening BEFORE UPDATE OF opening_quantity ON workflow_articles BEGIN SELECT RAISE(ABORT,'opening overwritten'); END;
        ''')
        openings = [(r['id'], r['opening_quantity']) for r in c.execute('SELECT id,opening_quantity FROM workflow_articles ORDER BY id')]
    shipped = ship(client, headers, warehouse.fin_a, '3').json()
    up = adjust(client, headers, warehouse.fin_a, '17', '30').json()
    down = adjust(client, headers, warehouse.fin_a, '30', '10', key='gudang:adjust-request-0002').json()
    assert adjust(client, headers, warehouse.fin_a, '17', '30').json()['id'] == up['id']
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        posting.cancel(c, down['id'], 'web:admin', 1, 'Hitung ulang kemudian')
        posting.cancel(c, shipped['id'], 'web:admin', 2, 'Kirim dibatalkan')
        assert [(r['id'], r['opening_quantity']) for r in c.execute('SELECT id,opening_quantity FROM workflow_articles ORDER BY id')] == openings
    assert movements(warehouse.fin_a) == [('-3', None), ('13', None), ('-20', None), ('20', 3), ('3', 1)]
