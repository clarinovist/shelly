"""Shared fixtures for the warehouse-app tests; every write goes to pytest's temporary SQLite."""
from types import SimpleNamespace

import pytest
from app import db, production_inventory as inventory, production_openings as openings
from app import production_workflow_schema as schema
from test_app import client
from workflow_v1 import install_v1

GUDANG = '/shelly/api/gudang'
WORKFLOW = '/shelly/api/production/workflow'
ORIGIN = 'https://suryakita.biz.id'
GUDANG_PASSWORD = 'test-gudang-password-long'
OPENING_DAY = '2026-01-01'
ARTICLES = (('FIN-A', 'Pelet A', 'product', '20'), ('FIN-B', 'Pelet B', 'product', '5'),
            ('RAW-1', 'Bahan 1', 'material', '8'), ('FIN-C', 'Pelet C', 'product', None))


def seed_articles(c):
    """Four articles: three with kg and a dated opening balance, one never reconciled."""
    c.commit()
    ids = {}
    for code, name, kind, opening in ARTICLES:
        c.execute('BEGIN IMMEDIATE')
        row = inventory.save_article(c, code, name, kind, 'web:admin', unit='kg' if opening else None)
        if opening:
            openings.save(c, row['id'], row['version'], OPENING_DAY, opening, 'web:admin', 'Saldo awal uji')
        c.commit()
        ids[code] = row['id']
    return SimpleNamespace(**{code.replace('-', '_').lower(): ident for code, ident in ids.items()})


def build(client, monkeypatch, install):
    monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED', 'true')
    monkeypatch.setenv('SHELLY_GUDANG_POSTING', 'true')
    monkeypatch.delenv('SHELLY_WORKFLOW_POSTING', raising=False)
    with db.connect() as c:
        install(c)
        openings.install(c)
        return seed_articles(c)


@pytest.fixture
def warehouse(client, monkeypatch):
    return build(client, monkeypatch, schema.install)


@pytest.fixture
def warehouse_v1(client, monkeypatch):
    return build(client, monkeypatch, install_v1)


def gudang_login(client, username='admin-gudang', password=GUDANG_PASSWORD):
    response = client.post(GUDANG + '/login', json={'username': username, 'password': password},
                           headers={'Origin': ORIGIN})
    if response.status_code != 200:
        return response, None
    return response, {'Origin': ORIGIN, 'X-CSRF-Token': response.json()['csrf'], 'Content-Type': 'application/json'}


@pytest.fixture
def headers(client, warehouse):
    response, result = gudang_login(client)
    assert response.status_code == 200, response.text
    return result


def balance(client, article_id):
    state = client.get(GUDANG + '/state').json()
    return next(a['balance'] for a in state['articles'] if a['id'] == article_id)


def count(table):
    with db.connect() as c:
        return c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]


def ship(client, headers, article_id, quantity, key='gudang:ship-request-0001', **extra):
    body = {'request_key': key, 'lines': [{'article_id': article_id, 'quantity': quantity}], **extra}
    return client.post(GUDANG + '/shipments', headers=headers, json=body)


def receive(client, headers, article_id, quantity, key='gudang:receive-request-001', **extra):
    body = {'request_key': key, 'lines': [{'article_id': article_id, 'quantity': quantity}], **extra}
    return client.post(GUDANG + '/receipts', headers=headers, json=body)


def adjustment_body(article_id, expected_balance, counted, key='gudang:adjust-request-0001', **extra):
    return {'request_key': key, 'article_id': article_id, 'expected_version': article_version(article_id),
            'expected_balance': expected_balance, 'counted': counted, 'reason': 'Hasil hitung fisik', **extra}


def adjust(client, headers, article_id, expected_balance, counted, key='gudang:adjust-request-0001', **extra):
    body = adjustment_body(article_id, expected_balance, counted, key, **extra)
    return client.post(GUDANG + '/adjustments', headers=headers, json=body)


def article_version(article_id):
    with db.connect() as c:
        return inventory.article(c, article_id)['version']
