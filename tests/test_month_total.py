"""Total produksi bulan berjalan: kg dan jumlah shift saja, tanpa rasio dan tanpa syarat meter."""
import time

import pytest

from app import db, production, production_entries as entries
from test_app import client, login  # noqa: F401
from test_daily_production import AFTER_DAY, DAY, factory, stamp

import app.production_shifts as shifts

URL = '/shelly/api/production/month-total'


def history_kg(c, config, now):
    months = [{'month': '2026-09', 'cost': 1, 'kwh': 1}]
    return shifts.history_months(c, 'meter1', months, now, config)[0]['production']['kg']


def test_month_total_kg_matches_history_month_kg(client):
    with db.connect() as c:
        config = factory(c)
        production.save_record(c, stamp('2026-09-17T05:00'), 250_000, 'test', 'web', operator_id=1, now=AFTER_DAY)
        total = shifts.month_total(c, AFTER_DAY)
        assert total['kg'] == history_kg(c, config, AFTER_DAY) == 1750
    assert total == {'month': '2026-09', 'kg': 1750, 'expected_shifts': 2, 'reported_shifts': 2, 'missing_shifts': 0}


def test_running_shift_counts_in_kg_but_not_in_finished_shifts(client):
    running = stamp('2026-09-18T08:00')
    with db.connect() as c:
        factory(c, night_kg=None)
        schedule = shifts.schedules(c)[0]['id']
        period = shifts.resolve(c, '2026-09-18', 1, schedule, running, allow_running=True)
        entries.create(c, period, 40_000, 'test', 'web', 'month-total-running', operator_id=1, now=running)
        total = shifts.month_total(c, running)
    assert total['kg'] == 1040
    assert (total['expected_shifts'], total['reported_shifts'], total['missing_shifts']) == (2, 1, 1)


def test_month_without_reports_has_no_kg(client):
    with db.connect() as c:
        factory(c)
        c.execute("UPDATE production_hours SET status='cancelled'")
        c.execute("UPDATE production_shift_entries SET status='cancelled'")
        total = shifts.month_total(c, AFTER_DAY)
    assert total['kg'] is None
    assert (total['expected_shifts'], total['reported_shifts'], total['missing_shifts']) == (2, 0, 2)


def test_zero_kg_is_not_missing(client):
    with db.connect() as c:
        factory(c, night_kg=0)
        c.execute("UPDATE production_hours SET grams=0")
        c.execute("UPDATE production_shift_entries SET grams=0")
        assert shifts.month_total(c, AFTER_DAY)['kg'] == 0


def test_month_follows_wib_not_utc(client):
    # 30 September 23.30 UTC sudah 1 Oktober di WIB.
    with db.connect() as c:
        factory(c)
        total = shifts.month_total(c, stamp('2026-10-01T06:30'))
    assert total['month'] == '2026-10' and total['kg'] is None


def test_month_total_needs_no_factory_meter(client):
    with db.connect() as c:
        config = factory(c)
        c.execute("INSERT INTO devices SELECT 'meter2',model,online,last_seen,payload FROM devices WHERE id='meter1'")
        assert shifts.history_months(c, 'meter1', [{'month': '2026-09'}], AFTER_DAY, config)[0]['production'] is None
        total = shifts.month_total(c, AFTER_DAY)
    assert total['kg'] == 1500 and total['reported_shifts'] == 2


@pytest.mark.parametrize('username', ['admin', 'viewer', 'inventory-control'])
def test_api_serves_every_dashboard_role(client, monkeypatch, username):
    with db.connect() as c:
        factory(c)
    monkeypatch.setattr(time, 'time', lambda: AFTER_DAY)
    login(client, username)
    response = client.get(URL + '?day=2020-01-01&month=2020-01')  # bulan ditentukan server
    assert response.status_code == 200
    assert response.json() == {'month': '2026-09', 'kg': 1500, 'expected_shifts': 2,
                               'reported_shifts': 2, 'missing_shifts': 0}
    assert DAY.startswith(response.json()['month'])


def test_api_refuses_anonymous_requests(client):
    assert client.get(URL).status_code == 401
