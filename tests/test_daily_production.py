"""kg hasil produksi di Histori harian/bulanan: hari produksi, bukan hari kalender."""
import time
from datetime import datetime

from app import db
from app.energy import TZ
from test_app import client, login  # noqa: F401
from test_production import seed

import app.production_shifts as shifts


def stamp(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=TZ).timestamp())


DAY = '2026-09-17'
AFTER_DAY = stamp('2026-09-18T08:00')


def factory(c, *, night_kg=500):
    """Two 12h shifts from 07:00; the night shift crosses midnight."""
    config = seed(c, stamp('2026-09-17T05:00'))
    schedule = shifts.create_schedule(c, DAY, '07:00', 2, 'admin', 0, stamp('2026-09-17T06:00'))
    c.execute('DELETE FROM energy_intervals')
    c.executemany('INSERT INTO energy_intervals VALUES (?,?,?,?)', [
        ('meter1', stamp('2026-09-17T07:00'), stamp('2026-09-17T19:00'), 120),
        ('meter1', stamp('2026-09-17T19:00'), stamp('2026-09-18T07:00'), 60),
        ('meter1', stamp('2026-09-18T07:00'), stamp('2026-09-18T08:00'), 10)])
    day_shift = shifts.resolve(c, DAY, 1, schedule['id'], AFTER_DAY)
    shifts.save(c, day_shift, 1_000_000, 'test', 'web', operator_id=1, now=AFTER_DAY)
    if night_kg is not None:
        night = shifts.resolve(c, DAY, 2, schedule['id'], AFTER_DAY)
        shifts.save(c, night, night_kg * 1000, 'test', 'web', operator_id=1, now=AFTER_DAY)
    return config


def test_day_ratio_uses_both_shift_windows_across_midnight(client):
    with db.connect() as c:
        config = factory(c)
        result = shifts.history_by_day(c, 'meter1', DAY, DAY, config, AFTER_DAY)
    day = result[DAY]
    assert day['kg'] == 1500 and day['kwh'] == 180
    assert day['ratio_ready'] and day['reported_periods'] == 2 and day['period_count'] == 2
    assert day['rp_per_kg'] == 180 * 1500 / 1500 and day['kwh_per_kg'] == 180 / 1500


def test_missing_shift_hides_ratio_but_keeps_kg(client):
    with db.connect() as c:
        config = factory(c, night_kg=None)
        day = shifts.history_by_day(c, 'meter1', DAY, DAY, config, AFTER_DAY)[DAY]
    assert day['kg'] == 1000 and day['missing_periods'] == 1 and day['reported_periods'] == 1
    assert not day['ratio_ready'] and day['rp_per_kg'] is None and day['kwh_per_kg'] is None


def test_running_night_shift_hides_ratio(client):
    with db.connect() as c:
        config = factory(c, night_kg=None)
        day = shifts.history_by_day(c, 'meter1', DAY, DAY, config, stamp('2026-09-17T20:00'))[DAY]
    assert day['open_periods'] == 1 and day['missing_periods'] == 0
    assert day['rp_per_kg'] is None and day['kg'] == 1000


def test_zero_kg_day_has_no_ratio(client):
    with db.connect() as c:
        config = seed(c, stamp('2026-09-17T05:00'))
        schedule = shifts.create_schedule(c, DAY, '07:00', 2, 'admin', 0, stamp('2026-09-17T06:00'))
        c.execute('DELETE FROM energy_intervals')
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',
                  ('meter1', stamp('2026-09-17T07:00'), stamp('2026-09-18T07:00'), 50))
        for number in (1, 2):
            p = shifts.resolve(c, DAY, number, schedule['id'], AFTER_DAY)
            shifts.save(c, p, 0, 'test', 'web', operator_id=1, now=AFTER_DAY)
        day = shifts.history_by_day(c, 'meter1', DAY, DAY, config, AFTER_DAY)[DAY]
    assert day['kg'] == 0 and day['ratio_ready'] and day['rp_per_kg'] is None


def test_other_meter_gets_no_production(client):
    with db.connect() as c:
        config = factory(c)
        assert shifts.history_by_day(c, 'meter2', DAY, DAY, config, AFTER_DAY) == {}
        months = [{'month': '2026-09', 'cost': 1, 'kwh': 1}]
        assert shifts.history_months(c, 'meter2', months, AFTER_DAY, config)[0]['production'] is None


def test_month_ratio_uses_only_reported_shift_windows(client):
    # Shift malam (60 kWh) belum dilaporkan: listriknya tidak boleh ikut rasio.
    months = [{'month': '2026-09', 'cost': 300000, 'kwh': 200}]
    with db.connect() as c:
        config = factory(c, night_kg=None)
        result = shifts.history_months(c, 'meter1', months, AFTER_DAY, config)
    assert 'production' not in months[0]  # input rows are not mutated
    p = result[0]['production']
    assert p['kg'] == 1000 and p['kwh_per_kg'] == 120 / 1000 and p['rp_per_kg'] == 120 * 1500 / 1000
    assert (p['expected_shifts'], p['reported_shifts'], p['missing_shifts'], p['ratio_shifts']) == (2, 1, 1, 1)


def test_month_ratio_when_all_shifts_reported(client):
    months = [{'month': '2026-09', 'cost': 300000, 'kwh': 200}]
    with db.connect() as c:
        config = factory(c)
        p = shifts.history_months(c, 'meter1', months, AFTER_DAY, config)[0]['production']
        no_tariff = shifts.history_months(c, 'meter1', months, AFTER_DAY, config | {'tariff': None})[0]['production']
    assert p['kg'] == 1500 and p['kwh_per_kg'] == 180 / 1500 and p['rp_per_kg'] == 180 * 1500 / 1500
    assert p['ratio_ready'] and p['ratio_shifts'] == 2
    assert no_tariff['rp_per_kg'] is None and no_tariff['kwh_per_kg'] == 180 / 1500


def test_month_ratio_skips_running_and_incomplete_energy_shifts(client):
    months = [{'month': '2026-09', 'cost': 1, 'kwh': 1}]
    with db.connect() as c:
        config = factory(c)
        running = shifts.history_months(c, 'meter1', months, stamp('2026-09-17T20:00'), config)[0]['production']
        c.execute('DELETE FROM energy_intervals WHERE start=?', (stamp('2026-09-17T19:00'),))
        gap = shifts.history_months(c, 'meter1', months, AFTER_DAY, config)[0]['production']
    for p in (running, gap):
        assert p['ratio_shifts'] == 1 and p['kwh_per_kg'] == 120 / 1000


def test_month_without_reports_has_no_ratio(client):
    with db.connect() as c:
        config = factory(c)
        c.execute("UPDATE production_hours SET status='cancelled'")
        c.execute("UPDATE production_shift_entries SET status='cancelled'")
        p = shifts.history_months(c, 'meter1', [{'month': '2026-09', 'cost': 1, 'kwh': 1}], AFTER_DAY, config)[0]['production']
    assert p['kg'] is None and not p['ratio_ready'] and p['rp_per_kg'] is None and p['kwh_per_kg'] is None


def test_cancelled_shift_hides_daily_ratio(client):
    with db.connect() as c:
        config = factory(c)
        c.execute("UPDATE production_hours SET status='cancelled' WHERE shift_number=2")
        c.execute("UPDATE production_shift_entries SET status='cancelled' WHERE shift_number=2")
        day = shifts.history_by_day(c, 'meter1', DAY, DAY, config, AFTER_DAY)[DAY]
    assert day['kg'] == 1000 and not day['ratio_ready'] and day['rp_per_kg'] is None


def test_api_adds_production_only_when_asked(client, monkeypatch):
    with db.connect() as c:
        factory(c)
        c.execute('DELETE FROM daily')
        c.execute('INSERT INTO daily VALUES (?,?,?,?,?,?)', ('meter1', DAY, 170, 86400, 0, 0))
    monkeypatch.setattr(time, 'time', lambda: AFTER_DAY)
    login(client, 'viewer')
    plain = client.get('/shelly/api/history?period=30d&device=meter1').json()
    assert all('production' not in d for d in plain['daily'])
    rich = client.get('/shelly/api/history?period=30d&device=meter1&production=true').json()
    row = next(d for d in rich['daily'] if d['day'] == DAY)
    assert row['production']['kg'] == 1500 and row['production']['ratio_ready']
    assert rich['daily_summary'] == plain['daily_summary']
    months = client.get('/shelly/api/monthly?device=meter1').json()['months']
    september = next(m for m in months if m['month'] == '2026-09')
    assert september['production']['kg'] == 1500


def test_efficiency_rating_boundaries():
    config = {'efficiency_target_kwh_per_kg': .5, 'efficiency_limit_kwh_per_kg': .6}
    assert shifts.efficiency_rating(.5, config) == 'efficient'
    assert shifts.efficiency_rating(.55, config) == 'attention'
    assert shifts.efficiency_rating(.6, config) == 'attention'
    assert shifts.efficiency_rating(.61, config) == 'wasteful'
    assert shifts.efficiency_rating(None, config) is None
    assert shifts.efficiency_rating(.4, {'efficiency_target_kwh_per_kg': .5}) is None
    assert shifts.efficiency_targets({}) is None


def test_day_and_month_carry_rating_only_with_ratio(client):
    targets = {'efficiency_target_kwh_per_kg': .1, 'efficiency_limit_kwh_per_kg': .15}
    with db.connect() as c:
        config = factory(c) | targets
        day = shifts.history_by_day(c, 'meter1', DAY, DAY, config, AFTER_DAY)[DAY]
        months = shifts.history_months(c, 'meter1', [{'month': '2026-09', 'cost': 1, 'kwh': 300}], AFTER_DAY, config)
    assert day['kwh_per_kg'] == .12 and day['rating'] == 'attention'
    assert months[0]['production']['kwh_per_kg'] == .12 and months[0]['production']['rating'] == 'attention'
    with db.connect() as c:
        partial = shifts.history_by_day(c, 'meter1', DAY, DAY, config, stamp('2026-09-17T20:00'))[DAY]
    assert partial['rating'] is None


def test_admin_sets_efficiency_targets_and_history_reports_them(client, monkeypatch):
    with db.connect() as c:
        factory(c)
        c.execute('DELETE FROM daily')
        c.execute('INSERT INTO daily VALUES (?,?,?,?,?,?)', ('meter1', DAY, 170, 86400, 0, 0))
    headers = login(client)
    base = {'site_name': 'Pabrik', 'tariff': 1500}
    put = lambda extra: client.put('/shelly/api/settings', json=base | extra, headers=headers)
    assert put({'efficiency_target_kwh_per_kg': .5}).status_code == 422
    assert put({'efficiency_target_kwh_per_kg': .6, 'efficiency_limit_kwh_per_kg': .5}).status_code == 422
    assert put({'efficiency_target_kwh_per_kg': 0, 'efficiency_limit_kwh_per_kg': .5}).status_code == 422
    assert put({'efficiency_target_kwh_per_kg': .1, 'efficiency_limit_kwh_per_kg': .2}).status_code == 200
    assert client.get('/shelly/api/settings').json()['efficiency_limit_kwh_per_kg'] == .2
    monkeypatch.setattr(time, 'time', lambda: AFTER_DAY)
    history = client.get('/shelly/api/history?period=30d&device=meter1&production=true').json()
    assert history['efficiency'] == {'target': .1, 'limit': .2}
    row = next(d for d in history['daily'] if d['day'] == DAY)
    assert row['production']['rating'] == 'attention'
    assert client.get('/shelly/api/monthly?device=meter1').json()['efficiency'] == {'target': .1, 'limit': .2}
    assert put({'efficiency_target_kwh_per_kg': None, 'efficiency_limit_kwh_per_kg': None}).status_code == 200
    assert client.get('/shelly/api/history?period=30d&device=meter1&production=true').json()['efficiency'] is None
