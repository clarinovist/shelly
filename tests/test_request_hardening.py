"""Requests that used to end in a 500, a lockout, or unbounded memory use."""
import sqlite3
import threading
import time

import pytest

from app import db, security
from test_app import client, login  # noqa: F401 - pytest fixture

HUGE = 10**30


def test_parallel_password_checks_are_bounded(monkeypatch):
    running, peak, lock = [0], [0], threading.Lock()

    def slow_scrypt(*args, **kwargs):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(.01)
        with lock:
            running[0] -= 1
        return b'x' * 64
    stored = security.hash_password('some-long-password')
    monkeypatch.setattr(security.hashlib, 'scrypt', slow_scrypt)

    threads = [threading.Thread(target=security.verify_password, args=('guess', stored)) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert 1 < peak[0] <= security.SCRYPT_PARALLEL


def test_login_reports_busy_when_no_password_slot_is_free(client, monkeypatch):
    monkeypatch.setattr(security, 'SCRYPT_SLOTS', threading.BoundedSemaphore(1))
    monkeypatch.setattr(security, 'SCRYPT_WAIT_SECONDS', .01)
    security.SCRYPT_SLOTS.acquire()

    response = client.post('/shelly/api/login', headers={'Origin': security.PUBLIC_ORIGIN},
                           json={'username': 'admin', 'password': 'test-admin-password-long'})

    assert response.status_code == 503


def test_sensor_with_rejected_token_does_not_lock_out_people(client):
    codes = [client.post('/shelly/api/thermo/ingest', json={'units': [{'id': 1, 'pv': 20}]},
                         headers={'Authorization': 'Bearer tk_old'}).status_code for _ in range(12)]

    assert codes[:10] == [401] * 10 and codes[10:] == [429] * 2
    login(client)


@pytest.mark.parametrize('path', [f'/shelly/api/alerts/{HUGE}/ack', f'/shelly/api/owners/{HUGE}/test'])
def test_oversized_ids_are_rejected(client, path):
    assert client.post(path, headers=login(client), json={}).status_code == 422


def test_oversized_kiosk_entry_id_is_rejected(client):
    origin = {'Origin': security.PUBLIC_ORIGIN}
    session = client.post('/shelly/api/kiosk/login', headers=origin,
                          json={'username': 'operator-produksi', 'password': 'test-kiosk-password-long'}).json()

    response = client.put(f'/shelly/api/production/kiosk/entries/{HUGE}', headers=origin | {'X-CSRF-Token': session['csrf']},
                          json={'kg': '1', 'expected_version': 1, 'reason': 'Salah ketik'})

    assert response.status_code == 422


def test_large_delete_body_is_rejected_before_parsing(client):
    response = client.request('DELETE', '/shelly/api/production/items/1', headers=login(client), content=b'x' * 20000)

    assert response.status_code == 413


def test_locked_database_is_a_retryable_503(client, monkeypatch):
    headers = login(client)
    connect = sqlite3.connect
    monkeypatch.setattr(db.sqlite3, 'connect', lambda path, timeout: connect(path, timeout=.05))
    holder = connect(db.DATA_DIR / 'shelly.sqlite3')
    try:
        holder.execute('BEGIN IMMEDIATE')
        response = client.put('/shelly/api/production/workers', headers=headers, json={'name': 'Budi'})
    finally:
        holder.rollback()
        holder.close()

    assert response.status_code == 503 and 'belum disimpan' in response.json()['detail']


def test_other_database_errors_stay_server_errors(client):
    headers = login(client)
    with db.connect() as c:
        c.execute('ALTER TABLE alerts RENAME TO alerts_gone')

    response = client.get('/shelly/api/alerts', headers=headers)

    assert response.status_code == 500 and 'alerts' not in response.text
