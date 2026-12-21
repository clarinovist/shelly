"""Cache alokasi tarif per hari: hasil tetap tepat, hari lama tidak dihitung ulang."""
from datetime import datetime, timedelta

import pytest

from app import billing, db, monthly
from app.energy import TZ
from test_app import client  # noqa: F401
from test_billing import CONFIG, rows, ts

DAYS = 91  # Lebih dari kapasitas lama (64) yang membuat rekap bulanan selalu meleset.
FIRST = datetime(2026, 9, 16, tzinfo=TZ)


@pytest.fixture(autouse=True)
def empty_cache():
    billing.clear_day_cache()
    yield
    billing.clear_day_cache()


@pytest.fixture
def computed(monkeypatch):
    calls, original = [], billing._day_parts

    def spy(day, *args):
        calls.append(day)
        return original(day, *args)

    monkeypatch.setattr(billing, '_day_parts', spy)
    return calls


def fill(c, days, device='meter1', kwh=1.0):
    for index in range(days):
        start = (FIRST + timedelta(days=index)).timestamp()
        c.executemany('INSERT INTO energy_intervals VALUES (?,?,?,?)',
                      [(device, start + hour * 3600, start + (hour + 1) * 3600, kwh) for hour in range(24)])
        c.execute('INSERT INTO daily VALUES (?,?,?,?,0,0)',
                  (device, (FIRST + timedelta(days=index)).date().isoformat(), 24 * kwh, 86400))


def test_long_monthly_recap_is_not_recomputed(client, computed):
    now = (FIRST + timedelta(days=DAYS - 1, hours=23)).timestamp()
    with db.connect() as c:
        fill(c, DAYS)
        first = monthly.recap(c, 'meter1', rows(c), now, CONFIG)
        assert len(computed) == DAYS
        assert monthly.recap(c, 'meter1', rows(c), now, CONFIG) == first
    assert len(computed) == DAYS


def test_new_interval_recomputes_only_its_day_without_stale_entries(client, computed):
    with db.connect() as c:
        c.execute('INSERT INTO daily VALUES (?,?,?,?,0,0)', ('meter1', '2026-09-16', 1, 3600))
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)', ('meter1', ts('16:00:00'), ts('17:00:00'), 1))
        assert billing.price_days(c, 'meter1', rows(c), CONFIG)[0]['cost'] == pytest.approx(1000)
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)', ('meter1', ts('17:00:00'), ts('18:00:00'), 1))
        c.execute('UPDATE daily SET kwh=2,seconds=7200')
        assert billing.price_days(c, 'meter1', rows(c), CONFIG)[0]['cost'] == pytest.approx(3000)
    assert len(computed) == 2
    assert len(billing._day_cache) == 1


def test_interval_straddling_midnight_invalidates_the_previous_day(client):
    with db.connect() as c:
        c.execute('INSERT INTO daily VALUES (?,?,?,?,0,0)', ('meter1', '2026-09-16', 2, 7200))
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)', ('meter1', ts('22:00:00'), ts('23:00:00'), 1))
        assert not billing.price_days(c, 'meter1', rows(c), CONFIG)[0]['tariff_complete']
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',
                  ('meter1', ts('23:00:00'), ts('01:00:00', '2026-09-17'), 2))
        assert billing.price_days(c, 'meter1', rows(c), CONFIG)[0]['cost'] == pytest.approx(2000)


def test_energy_moved_between_bands_is_detected(client):
    with db.connect() as c:
        fill(c, 1)
        before = billing.price_days(c, 'meter1', rows(c), CONFIG)[0]['wbp_kwh']
        c.execute('UPDATE energy_intervals SET kwh=0 WHERE start=?', (ts('10:00:00'),))
        c.execute('UPDATE energy_intervals SET kwh=2 WHERE start=?', (ts('18:00:00'),))
        assert billing.price_days(c, 'meter1', rows(c), CONFIG)[0]['wbp_kwh'] == pytest.approx(before + 1)


def test_devices_and_schedules_do_not_share_results(client):
    with db.connect() as c:
        fill(c, 1)
        fill(c, 1, device='meter2', kwh=3.0)
        other = c.execute("SELECT * FROM daily WHERE device='meter2'").fetchall()
        assert billing.price_days(c, 'meter1', rows(c), CONFIG)[0]['wbp_kwh'] == pytest.approx(5)
        assert billing.price_days(c, 'meter2', other, CONFIG)[0]['wbp_kwh'] == pytest.approx(15)
        shorter = CONFIG | {'wbp_start': '20:00'}
        assert billing.price_days(c, 'meter1', rows(c), shorter)[0]['wbp_kwh'] == pytest.approx(2)


def test_cache_stays_bounded(client, monkeypatch):
    monkeypatch.setattr(billing, 'DAY_CACHE_LIMIT', 3)
    with db.connect() as c:
        fill(c, 5)
        priced = billing.price_days(c, 'meter1', rows(c), CONFIG)
    assert all(r['tariff_complete'] for r in priced)
    assert len(billing._day_cache) == 3
