"""Worker identity is not Telegram authorization; all storage is isolated by client."""
import csv
import io
import json
import sqlite3
from contextlib import closing
import time
from datetime import datetime

import pytest

from app import db, production
from app.energy import TZ
from test_app import client, login
from test_production import seed, yesterday_start


def test_worker_and_reporter_registration_are_independent(client):
    headers = login(client)
    worker = client.put('/shelly/api/production/workers', json={'name': ' Budi '}, headers=headers)
    assert worker.status_code == 200
    assert worker.json()['name'] == 'Budi'
    config = client.get('/shelly/api/production/config').json()
    assert len(config['workers']) == 1
    assert config['reporters'] == config['operators'] == []
    assert client.put('/shelly/api/production/reporters', json={'telegram_id': '123', 'name': 'Petugas shift'}, headers=headers).status_code == 200
    config = client.get('/shelly/api/production/config').json()
    assert len(config['workers']) == len(config['reporters']) == 1
    assert config['reporters'][0]['name'] == 'Petugas shift'
    # Legacy endpoint still means a reporter, not a worker, and does not link identities.
    assert client.put('/shelly/api/production/operators', json={'telegram_id': '456', 'name': 'Pelapor kedua'}, headers=headers).status_code == 200
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM production_workers').fetchone()[0] == 1
        assert c.execute('SELECT COUNT(*) FROM telegram_owners').fetchone()[0] == 0
        assert c.execute('SELECT enabled FROM production_config').fetchone()[0] == 0


@pytest.mark.parametrize('path,body', [('workers', {'name': 'Budi'}), ('reporters', {'name': 'Pelapor', 'telegram_id': '123'})])
def test_worker_reporter_auth_csrf(client, path, body):
    url = '/shelly/api/production/' + path
    assert client.put(url, json=body, headers={'Origin': 'https://suryakita.biz.id'}).status_code == 401
    headers = login(client, 'viewer')
    assert client.put(url, json=body, headers=headers).status_code == 403
    login(client)
    assert client.put(url, json=body).status_code == 403
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM production_workers').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM production_operators').fetchone()[0] == 0


@pytest.mark.parametrize('name', ['', '   ', 'line\nbreak', 'tab\tname', 'x' * 81])
def test_worker_name_validation(client, name):
    headers = login(client)
    assert client.put('/shelly/api/production/workers', json={'name': name}, headers=headers).status_code in (400, 422)


def test_worker_update_duplicate_and_invalid_id(client):
    headers = login(client)
    def put(body):
        return client.put('/shelly/api/production/workers', json=body, headers=headers)
    first = put({'name': 'Budi'}).json()
    assert put({'name': 'bUDI'}).status_code == 409
    assert put({'name': 'Missing', 'id': 999}).status_code == 404
    assert put({'name': 'Bad', 'id': True}).status_code == 422
    assert put({'name': 'Bad', 'id': '1'}).status_code == 422
    assert put({'name': 'Bad', 'id': 2**63}).status_code == 422
    updated = put({'id': first['id'], 'name': 'Budi S', 'active': False})
    assert updated.status_code == 200 and updated.json()['active'] == 0
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM production_workers').fetchone()[0] == 1


def test_create_requires_active_explicit_worker_and_server_name(client):
    start = yesterday_start()
    with db.connect() as c:
        seed(c, start)
    headers = login(client)
    body = {'day': datetime.fromtimestamp(start, TZ).date().isoformat(), 'hour': 0, 'kg': '12,5'}
    for value in (None, 999):
        r = client.post('/shelly/api/production/records', json=body | {'operator_id': value}, headers=headers)
        assert r.status_code == 409
    assert client.post('/shelly/api/production/records', json=body | {'operator_id': True}, headers=headers).status_code == 422
    assert client.post('/shelly/api/production/records', json=body | {'operator_id': 2**63}, headers=headers).status_code == 422
    with db.connect() as c:
        c.execute('UPDATE production_workers SET active=0')
    assert client.post('/shelly/api/production/records', json=body | {'operator_id': 1}, headers=headers).status_code == 409
    with db.connect() as c:
        c.execute('UPDATE production_workers SET active=1')
        assert c.execute('SELECT COUNT(*) FROM production_audit').fetchone()[0] == 0
    assert client.post('/shelly/api/production/records', json=body | {'operator_id': 1, 'operator_name': 'Forged'}, headers=headers).status_code == 422
    r = client.post('/shelly/api/production/records', json=body | {'operator_id': 1}, headers=headers)
    assert r.status_code == 200
    assert r.json()['operator_name'] == 'Budi'
    assert r.json()['reported_by'] == r.json()['actor'] == 'web:admin'


def test_snapshot_correction_audit_and_original_reporter(client):
    start = yesterday_start()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        seed(c, start)
        c.execute('INSERT INTO production_workers(id,name,active,updated) VALUES (2,?,1,?)', ('Sari', time.time()))
        original = production.save_record(c, start, 1000, 'telegram:123 (Petugas)', 'telegram', operator_id=1)
        c.execute("UPDATE production_workers SET name='Budi baru',active=0 WHERE id=1")
        corrected = production.save_record(c, start, 2000, 'web:admin', 'web', 'Koreksi timbangan', 1, operator_id=1)
        assert corrected['operator_name'] == original['operator_name'] == 'Budi'
        assert corrected['reported_by'] == original['reported_by'] == 'telegram:123 (Petugas)'
        assert corrected['actor'] == 'web:admin'
        corrected = production.save_record(c, start, 2000, 'web:admin', 'web', 'Salah pilih operator', 2, operator_id=2)
        assert corrected['operator_name'] == 'Sari'
        audit = dict(c.execute('SELECT * FROM production_audit WHERE version=3').fetchone())
        assert (audit['before_operator_id'], audit['before_operator_name']) == (1, 'Budi')
        assert (audit['after_operator_id'], audit['after_operator_name']) == (2, 'Sari')
        with pytest.raises(production.ProductionError):
            production.save_record(c, start, 2000, 'web:admin', 'web', 'Stale correction', 2, operator_id=1)
        with pytest.raises(production.ProductionError):
            production.save_record(c, start, 2000, 'web:admin', 'web', 'Inactive worker', 3, operator_id=1)
        assert c.execute('SELECT COUNT(*) FROM production_audit').fetchone()[0] == 3
    headers = login(client)
    day = datetime.fromtimestamp(start, TZ).date().isoformat()
    row = client.get('/shelly/api/production/report?day=' + day).json()['rows'][0]
    assert row['operator_id'] == 2 and row['reported_by'] == 'telegram:123 (Petugas)'
    exported = list(csv.DictReader(io.StringIO(client.get('/shelly/api/production/export?day=' + day).text.lstrip('\ufeff'))))[0]
    assert exported['nama_operator'] == 'Sari'
    assert exported['pelapor_awal'] == 'telegram:123 (Petugas)'
    assert exported['pengubah_terakhir'] == 'web:admin'


def test_csv_worker_formula_is_literal(client):
    start = yesterday_start()
    with db.connect() as c:
        seed(c, start)
        c.execute('UPDATE production_workers SET name=?', ('=HYPERLINK("https://example.com")',))
        production.save_record(c, start, 1000, 'web:admin', 'web', operator_id=1)
    login(client)
    day = datetime.fromtimestamp(start, TZ).date().isoformat()
    rows = list(csv.DictReader(io.StringIO(client.get('/shelly/api/production/export?day=' + day).text.lstrip('\ufeff'))))
    assert rows[0]['nama_operator'].startswith("'=HYPERLINK")


def test_additive_migration_preserves_legacy_and_is_repeatable(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DATA_DIR', tmp_path)
    start = yesterday_start()
    with closing(sqlite3.connect(tmp_path / 'shelly.sqlite3')) as c, c:
        c.executescript('''
            CREATE TABLE production_hours (start INTEGER PRIMARY KEY, device TEXT NOT NULL, grams INTEGER NOT NULL, version INTEGER NOT NULL, actor TEXT NOT NULL, source TEXT NOT NULL, updated REAL NOT NULL);
            CREATE TABLE production_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, start INTEGER NOT NULL, version INTEGER NOT NULL, before_grams INTEGER, after_grams INTEGER NOT NULL, actor TEXT NOT NULL, source TEXT NOT NULL, reason TEXT NOT NULL, created REAL NOT NULL, UNIQUE(start,version));
            CREATE TABLE production_operators (telegram_id TEXT PRIMARY KEY, name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, updated REAL NOT NULL);
        ''')
        c.execute('INSERT INTO production_hours VALUES (?,?,?,?,?,?,?)', (start, 'meter1', 2000, 2, 'web:admin', 'web', 10))
        c.execute('INSERT INTO production_audit VALUES (1,?,1,NULL,1000,?,?,?,1)', (start, 'telegram:123 (Old)', 'telegram', ''))
        c.execute('INSERT INTO production_audit VALUES (2,?,2,1000,2000,?,?,?,10)', (start, 'web:admin', 'web', 'Correction'))
        c.execute('INSERT INTO production_operators VALUES (?,?,1,1)', ('123', 'Old'))
    db.initialize()
    with db.connect() as c:
        baseline = {table: [dict(r) for r in c.execute('SELECT * FROM ' + table)] for table in ('production_hours', 'production_audit', 'production_operators', 'production_config', 'settings')}
    db.initialize()
    with db.connect() as c:
        assert c.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert c.execute('SELECT COUNT(*) FROM production_workers').fetchone()[0] == 0
        for table, values in baseline.items():
            assert [dict(r) for r in c.execute('SELECT * FROM ' + table)] == values
        old = dict(c.execute('SELECT * FROM production_hours').fetchone())
        assert old['operator_id'] is old['operator_name'] is None
        assert old['reported_by'] == 'telegram:123 (Old)'
        corrected = production.save_record(c, start, 3000, 'web:other', 'web', 'Legacy correction', 2)
        assert corrected['reported_by'] == old['reported_by']
        assert corrected['operator_id'] is corrected['operator_name'] is None
        audit = c.execute('SELECT * FROM production_audit WHERE version=3').fetchone()
        assert audit['before_operator_id'] is audit['after_operator_id'] is None


def test_worker_limit_allows_updates_but_not_more_names(client):
    with db.connect() as c:
        c.executemany('INSERT INTO production_workers(name,active,updated) VALUES (?,1,?)',
                      [(f'Worker {i}', time.time()) for i in range(100)])
    headers = login(client)
    assert client.put('/shelly/api/production/workers', json={'name': 'Extra'}, headers=headers).status_code == 400
    assert client.put('/shelly/api/production/workers', json={'id': 1, 'name': 'Updated'}, headers=headers).status_code == 200


def test_reporter_revocation_clears_draft_without_changing_worker(client):
    headers = login(client)
    client.put('/shelly/api/production/workers', json={'name': 'Budi'}, headers=headers)
    client.put('/shelly/api/production/reporters', json={'telegram_id': '123', 'name': 'Petugas'}, headers=headers)
    with db.connect() as c:
        c.execute('INSERT INTO telegram_sessions VALUES (?,?,?,?,?)', ('bot', '123', 'worker', '{}', time.time() + 900))
    assert client.put('/shelly/api/production/reporters', json={'telegram_id': '123', 'name': 'Petugas', 'active': False}, headers=headers).status_code == 200
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM telegram_sessions').fetchone()[0] == 0
        assert c.execute('SELECT active FROM production_workers').fetchone()[0] == 1
