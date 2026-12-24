"""Corrections and cancellations of production whose stock was already used or shipped."""
import time
from datetime import datetime, timedelta

import pytest

from app import db, production_entries as entries, production_inventory as inventory, production_items as items
from app import production_openings as openings, production_shifts as shifts, production_workflow_schema as schema
from app.energy import TZ
from gudang_support import ORIGIN, gudang_login, ship
from test_app import client, login  # noqa: F401 - pytest fixture

KIOSK = '/shelly/api/production/kiosk'
PRODUCTION = '/shelly/api/production'
REASON = 'Salah ketik berat'


def day(offset=0):
    return (datetime.now(TZ) - timedelta(days=offset)).date().isoformat()


@pytest.fixture
def factory(client, monkeypatch):
    for name in ('SHELLY_WORKFLOW_ENABLED', 'SHELLY_GUDANG_POSTING', 'SHELLY_PRODUCTION_STOCK_AUTO'):
        monkeypatch.setenv(name, 'true')
    monkeypatch.delenv('SHELLY_WORKFLOW_POSTING', raising=False)

    def build(count=1, opening_day=None, opening='0'):
        now = time.time()
        with db.connect() as c:
            schema.install(c)
            openings.install(c)
            c.commit()
            c.execute('BEGIN IMMEDIATE')
            c.execute("INSERT INTO devices VALUES ('m1','x',1,?,'{}')", (now,))
            shifts.create_schedule(c, day(5), '00:00', 2, 'test', 0, now)
            worker = c.execute("INSERT INTO production_workers(name,active,updated) VALUES ('Budi',1,?)", (now,)).lastrowid
            goods = []
            for index in range(count):
                item = items.save_catalog(c, f'Pelet {index}', True)
                article = inventory.save_article(c, f'P{index}', f'Pelet {index}', 'product', 'web:admin', unit='kg')
                openings.save(c, article['id'], article['version'], opening_day or day(5), opening, 'web:admin', 'Saldo awal uji')
                c.execute('UPDATE workflow_articles SET production_item_id=? WHERE id=?', (item['id'], article['id']))
                goods.append((item['id'], article['id']))
        return worker, goods
    return build


def add_entry(worker, lines, *, offset=0, key='web:stock-test-0001'):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        period = shifts.periods(c, day(offset))[0]
        return entries.create(c, period, sum(int(kg) * 1000 for _, kg in lines), 'web:admin', 'web', key, operator_id=worker,
                              items=[{'item_id': item, 'kg': kg} for item, kg in lines])


def stock(article_id):
    with db.connect() as c:
        return float(inventory.balance(c, inventory.article(c, article_id)))


def correct(client, headers, entry, lines, version=1):
    return client.put(f'{PRODUCTION}/shifts/entries/{entry["id"]}', headers=headers, json={
        'expected_version': version, 'reason': REASON, 'items': [{'item_id': item, 'kg': kg} for item, kg in lines]})


def shipped(client, factory, made='100', sent='80'):
    worker, [(item, article)] = factory()
    entry = add_entry(worker, [(item, made)])
    _, gudang = gudang_login(client)
    assert ship(client, gudang, article, sent).status_code == 200
    return entry, item, article


@pytest.mark.parametrize('kg,left', [('110', 30), ('80', 0)])
def test_correction_after_shipment_applies_only_the_net_change(client, factory, kg, left):
    entry, item, article = shipped(client, factory)

    response = correct(client, login(client), entry, [(item, kg)])

    assert response.status_code == 200
    assert stock(article) == left


def test_correction_below_shipped_quantity_is_refused_without_changes(client, factory):
    entry, item, article = shipped(client, factory)

    response = correct(client, login(client), entry, [(item, '79')])

    assert response.status_code == 409 and 'minus 1 kg' in response.json()['detail']
    assert stock(article) == 20
    with db.connect() as c:
        assert entries.get(c, entry['id']) == entry


def test_cancelling_shipped_production_is_a_clear_conflict(client, factory):
    entry, _, article = shipped(client, factory)

    response = client.post(f'{PRODUCTION}/shifts/entries/{entry["id"]}/cancel', headers=login(client),
                           json={'expected_version': 1, 'reason': REASON})

    assert response.status_code == 409 and 'sudah terpakai atau dikirim' in response.json()['detail']
    assert stock(article) == 20


def test_moving_shipped_kg_to_another_item_is_refused(client, factory):
    worker, [(first, article), (second, other)] = factory(2)
    entry = add_entry(worker, [(first, '100')])
    _, gudang = gudang_login(client)
    ship(client, gudang, article, '80')

    response = correct(client, login(client), entry, [(second, '100')])

    assert response.status_code == 409
    assert (stock(article), stock(other)) == (20, 0)


def test_kiosk_correction_after_shipment(client, factory):
    worker, [(item, article)] = factory()
    response = client.post('/shelly/api/kiosk/login', headers={'Origin': ORIGIN},
                           json={'username': 'operator-produksi', 'password': 'test-kiosk-password-long'})
    headers = {'Origin': ORIGIN, 'X-CSRF-Token': response.json()['csrf'], 'Content-Type': 'application/json'}
    period = client.get(f'{KIOSK}/state').json()['period']
    entry = client.post(f'{KIOSK}/entries', headers=headers, json={
        'schedule_id': period['schedule_id'], 'shift_number': period['shift_number'], 'period_start': period['start'],
        'operator_id': worker, 'item_id': item, 'kg': '100', 'request_key': 'kiosk:stock-correction-1'}).json()
    _, gudang = gudang_login(client)
    ship(client, gudang, article, '80')

    accepted = client.put(f'{KIOSK}/entries/{entry["id"]}', headers=headers,
                          json={'kg': '110', 'expected_version': 1, 'reason': REASON})
    refused = client.put(f'{KIOSK}/entries/{entry["id"]}', headers=headers,
                         json={'kg': '10', 'expected_version': 2, 'reason': REASON})

    assert (accepted.status_code, refused.status_code) == (200, 409)
    assert stock(article) == 30


def test_entry_from_before_the_opening_day_is_corrected_without_touching_stock(client, factory, monkeypatch):
    worker, [(item, article)] = factory(opening_day=day(), opening='50')
    monkeypatch.setenv('SHELLY_PRODUCTION_STOCK_AUTO', 'false')
    entry = add_entry(worker, [(item, '5')], offset=1)
    monkeypatch.setenv('SHELLY_PRODUCTION_STOCK_AUTO', 'true')

    response = correct(client, login(client), entry, [(item, '7')])

    assert response.status_code == 200 and response.json()['grams'] == 7000
    assert stock(article) == 50


def test_posted_entry_cannot_move_before_the_opening_day(client, factory):
    worker, [(item, article)] = factory(opening_day=day(), opening='50')
    entry = add_entry(worker, [(item, '5')])
    with db.connect() as c:
        target = shifts.periods(c, day(1))[0]

    response = client.put(f'{PRODUCTION}/shifts/entries/{entry["id"]}', headers=login(client), json={
        'expected_version': 1, 'reason': REASON, 'items': [{'item_id': item, 'kg': '5'}], 'day': target['day'],
        'shift_number': target['shift_number'], 'schedule_id': target['schedule_id']})

    assert response.status_code == 409
    assert stock(article) == 55


def test_twenty_items_in_one_entry_are_posted(client, factory):
    worker, goods = factory(20)

    entry = add_entry(worker, [(item, '1') for item, _ in goods])

    assert len(entry['items']) == 20
    assert all(stock(article) == 1 for _, article in goods)


def test_product_with_stock_cannot_be_deleted_until_empty(client, factory):
    worker, [(item, article)] = factory()
    entry = add_entry(worker, [(item, '50')])
    headers = login(client)
    row = next(r for r in client.get('/shelly/api/production/workflow/catalog').json() if r['id'] == article)
    body = {'expected_version': row['version'], 'expected_item_updated': row['item_updated']}
    url = f'/shelly/api/production/workflow/articles/{article}'

    refused = client.request('DELETE', url, headers=headers, json=body)
    correct(client, headers, entry, [(item, '0')])
    accepted = client.request('DELETE', url, headers=headers, json=body)

    assert refused.status_code == 409 and 'masih memiliki stok 50 kg' in refused.json()['detail']
    assert accepted.status_code == 200
