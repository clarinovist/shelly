"""Cache energi per jendela shift: hasil tetap tepat, jendela lama tidak dihitung ulang."""
from datetime import datetime

import pytest

from app import billing, db, production
from app.energy import TZ
from test_app import client  # noqa: F401

TOU = {'tariff_mode': 'tou', 'tariff_lwbp': 1000, 'tariff_wbp': 2000, 'wbp_start': '17:00', 'wbp_end': '22:00',
       'tariff': 0}


def stamp(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=TZ).timestamp())


START, END = stamp('2026-09-17T07:00'), stamp('2026-09-17T19:00')


@pytest.fixture(autouse=True)
def empty_cache():
    production.clear_interval_cache()
    yield
    production.clear_interval_cache()


@pytest.fixture
def allocations(monkeypatch):
    calls, original = [], billing.allocations

    def spy(*args):
        calls.append(args[:2])
        return original(*args)

    monkeypatch.setattr(billing, 'allocations', spy)
    return calls


def fill(c, start=START, end=END, step=1800, kwh=1.0):
    c.executemany('INSERT INTO energy_intervals VALUES (?,?,?,?)',
                  [('meter1', t, t + step, kwh) for t in range(start, end, step)])


def config(c, **extra):
    return db.settings(c) | TOU | extra


def test_cached_result_matches_fresh_and_skips_allocation(client, allocations):
    with db.connect() as c:
        fill(c)
        cfg = config(c)
        first = production.interval_energy(c, 'meter1', START, END, cfg)
        computed = len(allocations)
        second = production.interval_energy(c, 'meter1', START, END, cfg)
    assert computed == 24 and len(allocations) == computed  # second call reused the split
    assert first == second
    assert first['kwh'] == 24 and first['complete']
    assert first['wbp_kwh'] == 4 and first['lwbp_kwh'] == 20  # 17:00-19:00 is WBP
    assert first['cost'] == 20 * 1000 + 4 * 2000


def test_new_or_changed_interval_recomputes(client, allocations):
    with db.connect() as c:
        fill(c, end=END - 1800)
        cfg = config(c)
        partial = production.interval_energy(c, 'meter1', START, END, cfg)
        fill(c, start=END - 1800)
        complete = production.interval_energy(c, 'meter1', START, END, cfg)
        c.execute('UPDATE energy_intervals SET kwh=3 WHERE start=?', (START,))
        changed = production.interval_energy(c, 'meter1', START, END, cfg)
    assert not partial['complete'] and partial['cost'] is None
    assert complete['complete'] and complete['kwh'] == 24
    assert changed['kwh'] == 26


def test_straddling_tail_change_recomputes(client):
    with db.connect() as c:
        fill(c, end=END - 1800)
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)', ('meter1', END - 1800, END + 1800, 2))
        cfg = config(c)
        before = production.interval_energy(c, 'meter1', START, END, cfg)
        c.execute('UPDATE energy_intervals SET kwh=4 WHERE start=?', (END - 1800,))
        after = production.interval_energy(c, 'meter1', START, END, cfg)
    assert before['kwh'] == 24 and after['kwh'] == 25  # 23 full + half of the straddling interval


def test_wbp_schedule_is_part_of_key_and_prices_are_not(client, allocations):
    with db.connect() as c:
        fill(c)
        base = production.interval_energy(c, 'meter1', START, END, config(c))
        calls = len(allocations)
        repriced = production.interval_energy(c, 'meter1', START, END, config(c, tariff_wbp=3000))
        assert len(allocations) == calls  # price change reuses the cached split
        moved = production.interval_energy(c, 'meter1', START, END, config(c, wbp_start='18:00'))
        assert len(allocations) > calls
        flat = production.interval_energy(c, 'meter1', START, END, config(c, tariff_mode='flat', tariff=1500))
    assert repriced['cost'] == 20 * 1000 + 4 * 3000
    assert moved['wbp_kwh'] == 2 and moved['lwbp_kwh'] == 22
    assert flat['cost'] == 24 * 1500 and flat['wbp_kwh'] is None and base['kwh'] == flat['kwh']


def test_other_device_and_window_do_not_share_entries(client):
    with db.connect() as c:
        fill(c)
        cfg = config(c)
        production.interval_energy(c, 'meter1', START, END, cfg)
        other = production.interval_energy(c, 'meter2', START, END, cfg)
        half = production.interval_energy(c, 'meter1', START, START + 21600, cfg)
    assert other['kwh'] == 0 and not other['complete']
    assert half['kwh'] == 12
