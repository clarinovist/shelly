"""HTTP access/activation boundaries; all SQLite data belongs to test_app.client."""
import importlib

import pytest
from app import db
from test_app import client, login
from test_production_workflow_store import ledger

BASE = '/shelly/api/production/workflow'


def test_status_auth_and_disabled_feature_has_no_schema_side_effect(client):
    assert client.get(BASE + '/status').status_code == 401
    login(client)
    result = client.get(BASE + '/status')
    assert result.status_code == 200 and result.json()['enabled'] is False
    assert result.json()['automatic_production_stock'] is False
    with db.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'workflow_%'").fetchone()[0] == 0


def test_status_reports_automatic_production_stock(ledger, client, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    monkeypatch.setenv('SHELLY_PRODUCTION_STOCK_AUTO', 'true')
    login(client)
    result = client.get(BASE + '/status')
    assert result.status_code == 200 and result.json()['automatic_production_stock'] is True


def test_enabled_without_approved_schema_fails_closed(client, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    login(client)
    assert client.get(BASE + '/articles').status_code == 503


def test_draft_crud_unknown_unit_viewer_csrf_export_and_no_post(ledger, client, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    headers = login(client)
    payload = {'code': 'RAW', 'name': '=Not a formula', 'kind': 'material'}
    assert client.post(BASE + '/articles', json=payload).status_code == 403
    r = client.post(BASE + '/articles', json=payload, headers=headers)
    assert r.status_code == 200, r.text
    identity = r.json()['id']
    value = {'request_key': 'browser-draft-0001', 'document': {'kind': 'receipt', 'day': '2026-09-19', 'reference': '=unsafe', 'lines': [{'article_id': identity, 'role': 'material', 'quantity': '12.3'}]}}
    r = client.post(BASE + '/documents', json=value, headers=headers)
    assert r.status_code == 200, r.text
    doc = r.json(); assert doc['status'] == 'draft'
    assert client.post(BASE + '/documents', json=value, headers=headers).json()['id'] == doc['id']
    assert client.get(BASE + '/stock').json()[0]['balance'] is None
    assert client.post(BASE + f'/documents/{doc["id"]}/post', json={'expected_version': 1}, headers=headers).status_code == 409
    exported = client.get(BASE + '/export').text
    assert "'=unsafe" in exported and "'=Not a formula" in exported
    assert 'belum direkonsiliasi' in exported
    revision = {'expected_version': 1, 'reason': 'Perbaiki jumlah', 'document': {**value['document'], 'lines': [{'article_id': identity, 'role': 'material', 'quantity': '11'}]}}
    assert client.put(BASE + f'/documents/{doc["id"]}', json=revision, headers=headers).json()['version'] == 2
    assert client.put(BASE + f'/documents/{doc["id"]}', json=revision, headers=headers).status_code == 409
    assert client.get(BASE + f'/documents/{doc["id"]}/audit').json()['total'] == 2
    assert client.post(BASE + f'/documents/{doc["id"]}/cancel', json={'expected_version': 2, 'reason': 'Batalkan draf salah'}, headers=headers).status_code == 200
    headers = login(client, 'viewer')
    assert client.get(BASE + '/documents').status_code == 200
    assert client.post(BASE + '/articles', json=payload, headers=headers).status_code == 403
    assert client.post(BASE + '/documents', json=value, headers=headers).status_code == 403


def test_inventory_control_can_create_edit_and_cancel_drafts_but_not_admin_actions(ledger, client, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    admin_headers = login(client)
    article = client.post(BASE + '/articles', json={'name': 'Pelet akses', 'kind': 'product', 'unit': 'kg'}, headers=admin_headers).json()
    headers = login(client, 'inventory-control')
    created = client.post(BASE + '/documents', headers=headers, json={
        'request_key': 'inventory-draft-0001',
        'document': {'kind': 'shipment', 'day': '2026-09-19', 'customer': 'Tujuan uji',
                     'lines': [{'article_id': article['id'], 'role': 'output', 'quantity': '2', 'unit': 'kg'}]},
    })
    assert created.status_code == 200, created.text
    row = created.json()
    assert row['reported_by'] == 'web:inventory-control'
    revised = client.put(BASE + f'/documents/{row["id"]}', headers=headers, json={
        'expected_version': 1, 'reason': 'Koreksi jumlah kirim',
        'document': {'kind': 'shipment', 'day': '2026-09-19', 'customer': 'Tujuan uji',
                     'lines': [{'article_id': article['id'], 'role': 'output', 'quantity': '3', 'unit': 'kg'}]},
    })
    assert revised.status_code == 200 and revised.json()['version'] == 2
    assert client.post(BASE + f'/documents/{row["id"]}/post', headers=headers,
                       json={'expected_version': 2}).status_code == 403
    assert client.post(BASE + '/articles', headers=headers,
                       json={'name': 'Blocked master', 'kind': 'product', 'unit': 'kg'}).status_code == 403
    assert client.put(BASE + f'/articles/{article["id"]}/opening', headers=headers, json={
        'expected_version': article['version'], 'day': '2026-09-19', 'quantity': '10', 'reason': 'Blocked opening',
    }).status_code == 403
    cancelled = client.post(BASE + f'/documents/{row["id"]}/cancel', headers=headers,
                            json={'expected_version': 2, 'reason': 'Batalkan draf kirim'})
    assert cancelled.status_code == 200 and cancelled.json()['status'] == 'cancelled'


def test_inventory_control_cannot_cancel_posted_stock(ledger, client, monkeypatch):
    from test_production_workflow_store import article, ready, create, body, mod
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE'); article(c); ready(c, 1)
        row = create(c, body(quantity='1'))
        mod('workflow_posting').finalize(c, row['id'], 'web:admin', 1)
    headers = login(client, 'inventory-control')
    response = client.post(BASE + f'/documents/{row["id"]}/cancel', headers=headers,
                           json={'expected_version': 2, 'reason': 'Tidak boleh reversal'})
    assert response.status_code == 403
    with db.connect() as c:
        assert mod('workflow_store').get(c, row['id'])['status'] == 'posted'
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 1


def test_stock_movement_history_is_paged_and_keeps_reversal(ledger, client, monkeypatch):
    from test_production_workflow_store import article, ready, create, body, mod
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE'); article(c); ready(c, 1)
        r = create(c, body(quantity='1.25'))
        mod('workflow_posting').finalize(c, r['id'], 'web:admin', 1)
        mod('workflow_posting').cancel(c, r['id'], 'web:admin', 2, 'Koreksi penerimaan')
    login(client, 'viewer')
    data = client.get(BASE + '/stock/1/movements?limit=1').json()
    assert data['total'] == 2 and len(data['rows']) == 1
    assert data['rows'][0]['quantity'] == '-1.25' and data['rows'][0]['reversal_of'] is not None
    assert data['rows'][0]['document_id'] == r['id']


def test_rate_limiter_and_strict_payload(ledger, client, monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    headers = login(client)
    module = importlib.import_module('app.production_workflow_api')
    module.limiter.clear()
    monkeypatch.setattr(module, 'READ_LIMIT', 3)
    for _ in range(3):
        assert client.get(BASE + '/stock').status_code == 200
    assert client.get(BASE + '/stock').status_code == 429
    module.limiter.clear()
    assert client.post(BASE + '/articles', json={'name': 'x', 'code': 'X', 'kind': 'material', 'unit': 'pcs'}, headers=headers).status_code == 422
