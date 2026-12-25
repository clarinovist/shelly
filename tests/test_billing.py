import csv
import io
import json
import time
from datetime import datetime

import pytest

from app import billing, collector, db
from app.energy import TZ, period_totals
from test_app import client, login, sample


CONFIG = db.DEFAULT_SETTINGS | {'tariff_mode': 'tou', 'tariff_lwbp': 1000,
                               'tariff_wbp': 2000, 'wbp_start': '17:00', 'wbp_end': '22:00'}


def ts(clock, day='2026-09-16'):
    return datetime.fromisoformat(day + 'T' + clock).replace(tzinfo=TZ).timestamp()


def rows(c):
    return c.execute('SELECT * FROM daily WHERE device=? ORDER BY day', ('meter1',)).fetchall()


@pytest.mark.parametrize('clock,expected', [('16:59:59', 'lwbp'), ('17:00:00', 'wbp'),
    ('21:59:59', 'wbp'), ('22:00:00', 'lwbp'), ('00:00:00', 'lwbp')])
def test_tariff_boundary(clock, expected):
    assert billing.band_at(ts(clock), CONFIG) == expected


def test_split_tariff_boundary_conserves_counter():
    parts = billing.allocations(ts('16:59:00'), ts('17:01:00'), 2, CONFIG)
    assert [(p['band'], p['kwh']) for p in parts] == [('lwbp', 1), ('wbp', 1)]
    assert sum(p['seconds'] for p in parts) == 120
    # A tariff-boundary split is exact; only gaps and midnight splits are estimates.
    assert sum(p['estimated_seconds'] for p in parts) == 0
    inside = billing.allocations(ts('17:00:00'), ts('17:01:00'), 1, CONFIG)
    assert inside[0]['estimated_seconds'] == 0
    gap = billing.allocations(ts('17:00:00'), ts('17:10:00'), 1, CONFIG)
    assert sum(p['estimated_seconds'] for p in gap) == 600
    midnight = billing.allocations(ts('23:59:00'), ts('00:01:00', '2026-09-17'), 2, CONFIG)
    assert sum(p['estimated_seconds'] for p in midnight) == 120


def test_overnight_and_midnight_schedule():
    config = CONFIG | {'wbp_start': '22:00', 'wbp_end': '05:00'}
    assert billing.band_at(ts('00:00:00'), config) == 'wbp'
    assert billing.band_at(ts('04:59:59'), config) == 'wbp'
    assert billing.band_at(ts('05:00:00'), config) == 'lwbp'
    parts = billing.allocations(ts('21:00:00'), ts('06:00:00', '2026-09-17'), 9, config)
    assert sum(p['kwh'] for p in parts if p['band'] == 'wbp') == pytest.approx(7)
    assert sum(p['kwh'] for p in parts if p['band'] == 'lwbp') == pytest.approx(2)
    assert {p['day'] for p in parts} == {'2026-09-16', '2026-09-17'}
    midnight = CONFIG | {'wbp_start': '00:00', 'wbp_end': '05:30'}
    assert billing.band_at(ts('00:00:00'), midnight) == 'wbp'
    assert billing.band_at(ts('05:30:00'), midnight) == 'lwbp'


def test_long_interval_conservation():
    start, end = ts('00:00:00'), ts('00:00:00', '2026-09-19')
    parts = billing.allocations(start, end, 72, CONFIG)
    assert sum(p['kwh'] for p in parts) == pytest.approx(72)
    assert sum(p['kwh'] for p in parts if p['band'] == 'wbp') == pytest.approx(15)
    assert sum(p['estimated_seconds'] for p in parts) == end - start


def test_prices_switch_schedule_no_double_count_or_raw_dependency(client):
    with db.connect() as c:
        collector.ingest(c, sample(ts('16:00:00'), 1000))
        collector.ingest(c, sample(ts('18:00:00'), 3000))
        collector.ingest(c, sample(ts('18:00:00'), 3000))
        first = billing.price_days(c, 'meter1', rows(c), CONFIG)[0]
        assert first['lwbp_kwh'] == pytest.approx(1)
        assert first['wbp_kwh'] == pytest.approx(1)
        assert first['cost'] == pytest.approx(3000)
        assert first['tariff_complete']
        alternate = billing.price_days(c, 'meter1', rows(c), CONFIG | {'wbp_start': '18:00'})[0]
        assert alternate['cost'] == pytest.approx(2000)
        free = billing.price_days(c, 'meter1', rows(c), CONFIG | {'tariff_lwbp': 0, 'tariff_wbp': 0})[0]
        assert free['cost'] == 0
        flat = billing.price_days(c, 'meter1', rows(c), CONFIG | {'tariff_mode': 'flat', 'tariff': 1500})[0]
        assert flat['cost'] == pytest.approx(3000)
        assert flat['lwbp_kwh'] is None
        c.execute('DELETE FROM samples')
        assert billing.price_days(c, 'meter1', rows(c), CONFIG)[0]['cost'] == pytest.approx(3000)


def test_ledger_backfill_idempotent_preserves_history_and_settings(client):
    with db.connect() as c:
        collector.ingest(c, sample(ts('16:00:00'), 1000))
        collector.ingest(c, sample(ts('17:00:00'), 2000))
        collector.ingest(c, sample(ts('18:00:00'), 5))  # reset excluded
        collector.ingest(c, sample(ts('19:00:00'), 1005))
        original = [tuple(r) for r in rows(c)]
        config_bytes = c.execute('SELECT value FROM settings').fetchone()[0]
        c.execute('DELETE FROM energy_intervals')
        c.execute("DELETE FROM meta WHERE key='interval_ledger_v1'")
    db.initialize()
    db.initialize()
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM energy_intervals').fetchone()[0] == 2
        assert [tuple(r) for r in rows(c)] == original
        assert c.execute('SELECT value FROM settings').fetchone()[0] == config_bytes
        assert billing.price_days(c, 'meter1', rows(c), CONFIG)[0]['cost'] == pytest.approx(3000)


def test_missing_pre_retention_detail_not_priced(client):
    with db.connect() as c:
        c.execute('INSERT INTO daily VALUES (?,?,?,?,?,?)', ('meter1', '2026-09-16', 10, 3600, 0, 0))
        row = billing.price_days(c, 'meter1', rows(c), CONFIG)[0]
        assert row['cost'] is None
        assert row['tariff_unknown_kwh'] == 10
        assert row['tariff_unknown_seconds'] == 3600
        assert billing.account_month_cost(c, '2026-09', CONFIG) is None


def test_price_straddling_midnight_matches_daily(client):
    with db.connect() as c:
        collector.ingest(c, sample(ts('21:00:00'), 0))
        collector.ingest(c, sample(ts('01:00:00', '2026-09-17'), 4000))
        priced = billing.price_days(c, 'meter1', rows(c), CONFIG)
        assert [r['cost'] for r in priced] == pytest.approx([4000, 1000])
        assert all(r['tariff_complete'] for r in priced)
        assert sum(r['lwbp_kwh'] + r['wbp_kwh'] for r in priced) == pytest.approx(4)


def test_budget_uses_tou_for_all_meters(client):
    with db.connect() as c:
        for device in ('meter1', 'meter2'):
            collector.ingest(c, sample(ts('16:00:00'), 0) | {'id': device})
            collector.ingest(c, sample(ts('18:00:00'), 2000) | {'id': device})
        assert billing.account_month_cost(c, '2026-09', CONFIG) == pytest.approx(6000)
        collector.evaluate_alerts(c, ts('18:00:00'), CONFIG | {'monthly_budget': 5500})
        assert c.execute("SELECT COUNT(*) FROM alerts WHERE kind='budget' AND resolved IS NULL").fetchone()[0] == 1
        collector.evaluate_alerts(c, ts('18:00:00'), CONFIG | {'monthly_budget': 7000})
        assert c.execute("SELECT COUNT(*) FROM alerts WHERE kind='budget' AND resolved IS NULL").fetchone()[0] == 0


def test_projection_uses_blended_cost():
    base = {'month_kwh': 100, 'forecast_kwh': 300}
    rows = [{'day': '2026-09-16', 'cost': 150000, 'lwbp_kwh': 50, 'wbp_kwh': 50,
             'lwbp_cost': 50000, 'wbp_cost': 100000, 'tariff_unknown_kwh': 0,
             'tariff_unknown_seconds': 0, 'tariff_estimated_seconds': 0}]
    billing.cost_totals(rows, base, ts('18:00:00'), CONFIG)
    assert base['forecast_cost'] == 450000
    assert base['today_cost'] == 150000


def test_cost_totals_partial_month_uses_priced_energy_for_forecast():
    base = {'month_kwh': 200, 'forecast_kwh': 400}
    rows = [
        {'day': '2026-09-16', 'kwh': 100, 'cost': 150000, 'lwbp_kwh': 50, 'wbp_kwh': 50,
         'lwbp_cost': 50000, 'wbp_cost': 100000, 'tariff_unknown_kwh': 0,
         'tariff_unknown_seconds': 0, 'tariff_estimated_seconds': 0},
        {'day': '2026-09-17', 'kwh': 100, 'cost': None, 'lwbp_kwh': 50, 'wbp_kwh': 50,
         'lwbp_cost': None, 'wbp_cost': None, 'tariff_unknown_kwh': 100,
         'tariff_unknown_seconds': 3600, 'tariff_estimated_seconds': 0},
    ]
    billing.cost_totals(rows, base, ts('18:00:00'), CONFIG)
    assert base['month_cost'] == 150000
    assert base['month_priced_days'] == 1 and base['month_unpriced_days'] == 1
    assert base['forecast_cost'] == 600000


def test_budget_partial_month_alarms_only_when_already_over(client):
    with db.connect() as c:
        c.execute('INSERT INTO daily VALUES (?,?,?,?,?,?)', ('meter1', '2026-09-16', 10, 3600, 0, 0))
        collector.ingest(c, sample(ts('16:00:00', '2026-09-17'), 0))
        collector.ingest(c, sample(ts('18:00:00', '2026-09-17'), 2000))
        total, unpriced = billing.account_month_cost_detail(c, '2026-09', CONFIG)
        assert total == pytest.approx(3000) and unpriced == 1
        collector.evaluate_alerts(c, ts('18:00:00', '2026-09-17'), CONFIG | {'monthly_budget': 5000})
        assert c.execute("SELECT COUNT(*) FROM alerts WHERE kind='budget' AND resolved IS NULL").fetchone()[0] == 0
        collector.evaluate_alerts(c, ts('18:00:00', '2026-09-17'), CONFIG | {'monthly_budget': 1000})
        assert c.execute("SELECT COUNT(*) FROM alerts WHERE kind='budget' AND resolved IS NULL").fetchone()[0] == 1


@pytest.mark.parametrize('change', [ {'tariff_lwbp': None}, {'tariff_wbp': None}, {'wbp_start': None},
    {'wbp_start': '17:00', 'wbp_end': '17:00'}, {'wbp_start': '24:00'}, {'wbp_end': '22:60'},
    {'tariff_mode': 'invalid'}, {'tariff_wbp': -1} ])
def test_invalid_tou_settings_rejected(client, change):
    headers = login(client)
    payload = {k: CONFIG[k] for k in billing.TARIFF_FIELDS} | {'site_name': 'Test'} | change
    assert client.put('/shelly/api/settings', json=payload, headers=headers).status_code == 422
    assert db.settings()['tariff_mode'] == 'flat'


def test_api_dashboard_history_csv_and_legacy_client(client, monkeypatch):
    day = datetime.now(TZ).date().isoformat()
    now = ts('18:00:00', day)
    monkeypatch.setattr(time, 'time', lambda: now)
    headers = login(client)
    with db.connect() as c:
        collector.ingest(c, sample(ts('16:00:00', day), 0))
        collector.ingest(c, sample(ts('18:00:00', day), 2000))
    payload = {k: CONFIG[k] for k in billing.TARIFF_FIELDS} | {'site_name': 'Test'}
    assert client.put('/shelly/api/settings', json=payload, headers=headers).status_code == 200
    # Old clients not sending tariff mode must not switch active mode back to flat.
    assert client.put('/shelly/api/settings', json={'site_name': 'Changed label', 'tariff': 900}, headers=headers).status_code == 200
    assert db.settings()['tariff_mode'] == 'tou'
    d = client.get('/shelly/api/dashboard').json()
    assert d['totals']['month_cost'] == pytest.approx(3000)
    assert d['billing']['active_band'] == 'wbp'
    h = client.get('/shelly/api/history?period=30d').json()
    assert h['daily'][0]['cost'] == d['totals']['month_cost']
    result = list(csv.DictReader(io.StringIO(client.get('/shelly/api/export').text.lstrip('\ufeff'))))
    assert float(result[0]['biaya_energi_Rp']) == 3000
    assert result[0]['WBP_mulai_WIB'] == '17:00'
    assert float(result[0]['LWBP_kWh']) == 1
    # Nulling an active TOU field via legacy payload must fail merged validation.
    assert client.put('/shelly/api/settings', json={'site_name': 'Test', 'tariff_wbp': None}, headers=headers).status_code == 400
    assert db.settings()['tariff_wbp'] == 2000
    assert client.put('/shelly/api/settings', json={'site_name': 'Test', 'tariff_mode': 'flat'}, headers=headers).status_code == 200
    assert db.settings()['tariff_wbp'] == 2000  # retained for switching back
    assert client.get('/shelly/api/dashboard').json()['totals']['month_cost'] == 1800


@pytest.mark.parametrize('schedule', [('17:00', '22:00'), ('22:00', '05:00'), ('00:00', '06:30')])
def test_single_band_shortcut_matches_exact_split(schedule):
    """Jalur cepat harus identik dengan pembagian lengkap, termasuk di sekitar batas."""
    config = CONFIG | {'wbp_start': schedule[0], 'wbp_end': schedule[1]}
    edges = [ts(f'{hour:02d}:{minute:02d}:00') for hour in (0, 5, 6, 12, 17, 22, 23) for minute in (0, 30, 59)]
    offsets = (-60, -30.25, -.0005, 0, .0005, 15.5)
    shortcuts = 0
    for start in (edge + offset for edge in edges for offset in offsets):
        for length in (.0004, 30.017, 60, 299.9, 300.5, 7200, 100000):
            exact = billing._split_allocations(start, start + length, .4321, config)
            assert billing.allocations(start, start + length, .4321, config) == exact
            shortcuts += billing._single_allocation(start, start + length, .4321, config) is not None
    assert shortcuts > 200
