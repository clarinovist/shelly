"""Read-only calendar-day summaries: partial/missing days are not zero/full days."""
from datetime import datetime
import json
import time

import pytest

from app import billing, collector, db
from app.energy import TZ
from test_app import client, login, sample
from test_billing import CONFIG

NOW = datetime(2026, 10, 2, 12, tzinfo=TZ).timestamp()


def module():
    from app import daily_energy
    return daily_energy


def row(day, kwh=24, seconds=86400, cost=24000, **extra):
    return dict(day=day, kwh=kwh, seconds=seconds, cost=cost, resets=0,
                estimated_seconds=0, tariff_estimated_seconds=0) | extra


def test_average_only_completed_covered_days_with_shared_cost_denominator():
    rows = [row('2026-09-30', 0, cost=0), row('2026-10-01', 48, cost=48000),
            row('2026-10-02', 12, seconds=43200, cost=12000),
            row('2026-09-29', 9, seconds=3600, cost=9000),
            row('2026-09-28', 1, resets=1), row('2026-09-27', 0, seconds=0, cost=0),
            row('2026-10-03', 999), row('2026-09-01', 999)]
    result = module().summarize(rows, NOW)
    assert result['start_day'] == '2026-09-03' and result['end_day'] == '2026-10-02'
    assert result['recorded_days'] == 5 and result['missing_days'] == 25
    assert result['complete_days'] == 2 and result['partial_days'] == 2
    assert result['average_kwh'] == 24 and result['average_cost'] == 24000
    assert result['total_kwh'] == 70 and result['total_cost'] == 93000
    assert result['today_kwh'] == 12 and result['today_cost'] == 12000
    rows[1]['cost'] = None
    result = module().summarize(rows, NOW)
    assert result['average_kwh'] == 24 and result['average_cost'] is None
    assert result['total_cost'] is None


@pytest.mark.parametrize('rows', [[], [row('2026-10-02', 0, seconds=0, cost=0)]])
def test_no_observations_not_zero(rows):
    result = module().summarize(rows, NOW)
    for key in ('total_kwh', 'total_cost', 'today_kwh', 'today_cost', 'average_kwh', 'average_cost'):
        assert result[key] is None
    assert result['recorded_days'] == result['complete_days'] == 0
    assert result['missing_days'] == 30


def test_zero_full_day_estimates_and_wib_midnight():
    midnight = datetime(2026, 10, 2, tzinfo=TZ).timestamp()
    rows = [row('2026-10-01', 0, cost=0, estimated_seconds=86400), row('2026-10-02', 0, seconds=0, cost=0)]
    result = module().summarize(rows, midnight)
    assert result['average_kwh'] == result['average_cost'] == 0
    assert result['estimated_complete_days'] == 1 and result['complete_days'] == 1
    assert result['today_cost'] is None
    assert module().summarize(rows, midnight - 1)['complete_days'] == 0
    assert module().annotate(rows, midnight)[0]['day_status'] == 'complete'


def test_daily_quality_current_partial_missing_reset_and_tolerance():
    rows = [row('2026-10-01', seconds=86399.999), row('2026-09-30', seconds=86399),
            row('2026-09-29', resets=1), row('2026-09-28', seconds=0), row('2026-10-02')]
    original = [r.copy() for r in rows]
    annotated = module().annotate(rows, NOW)
    assert [r['day_status'] for r in annotated] == ['complete', 'partial', 'partial', 'missing', 'ongoing']
    assert [r['average_eligible'] for r in annotated] == [True, False, False, False, False]
    assert rows == original


def test_api_summary_current_month_independent_of_30_day_average_meter_scoped(client, monkeypatch):
    monkeypatch.setattr(time, 'time', lambda: NOW)
    with db.connect() as c:
        c.execute('UPDATE settings SET value=?', (json.dumps(db.settings(c) | {'tariff': 1000}),))
        for device in ('meter1', 'meter2'):
            collector.ingest(c, sample(NOW - 10) | {'id': device})
        c.executemany('INSERT INTO daily VALUES (?,?,?,?,?,?)', [
            ('meter1', '2026-09-30', 24, 86400, 0, 0), ('meter1', '2026-10-01', 48, 86400, 0, 0),
            ('meter1', '2026-10-02', 12, 43200, 0, 0), ('meter2', '2026-10-01', 100, 86400, 0, 0)])
        before = [tuple(r) for r in c.execute('SELECT * FROM daily')]
    assert client.get('/shelly/api/history').status_code == 401
    login(client, 'viewer')
    dashboard = client.get('/shelly/api/dashboard?device=meter1').json()
    assert dashboard['totals']['month_kwh'] == 60
    assert dashboard['totals']['month_cost'] == 60000
    summary = dashboard['daily_summary']
    assert summary['total_kwh'] == 84 and summary['average_kwh'] == 36 and summary['average_cost'] == 36000
    history = client.get('/shelly/api/history?period=30d&device=meter1').json()
    assert history['daily_summary'] == summary
    assert [r['day_status'] for r in history['daily']] == ['complete', 'complete', 'ongoing']
    assert client.get('/shelly/api/dashboard?device=meter2').json()['daily_summary']['average_kwh'] == 100
    assert client.get('/shelly/api/history?period=24h&device=meter1').json()['daily_summary']['average_kwh'] is None
    assert client.get('/shelly/api/history?period=invalid').status_code == 422
    with db.connect() as c:
        assert [tuple(r) for r in c.execute('SELECT * FROM daily')] == before
        assert c.execute('SELECT COUNT(*) FROM production_hours').fetchone()[0] == 0


def test_tou_averages_use_priced_intervals_not_flat_or_latest_band(client):
    start = datetime(2026, 10, 1, tzinfo=TZ).timestamp()
    with db.connect() as c:
        collector.ingest(c, sample(start, 0)); collector.ingest(c, sample(start + 86400, 24000))
        raw = c.execute('SELECT * FROM daily').fetchall()
        priced = billing.price_days(c, 'meter1', raw, CONFIG)
        summary = module().summarize(priced, NOW)
        assert summary['average_kwh'] == 24 and summary['average_cost'] == 29000
        assert summary['estimated_complete_days'] == 1
        c.execute('DELETE FROM energy_intervals')
        missing = module().summarize(billing.price_days(c, 'meter1', raw, CONFIG), NOW)
        assert missing['average_kwh'] == 24 and missing['average_cost'] is None
        unset = module().summarize(billing.price_days(c, 'meter1', raw, db.DEFAULT_SETTINGS), NOW)
        assert unset['average_cost'] is None


def test_last_day_of_31_day_month_keeps_month_total_but_average_window_is_30(client, monkeypatch):
    now = datetime(2026, 10, 31, 12, tzinfo=TZ).timestamp()
    monkeypatch.setattr(time, 'time', lambda: now)
    with db.connect() as c:
        collector.ingest(c, sample(now - 10))
        c.execute('UPDATE settings SET value=?', (json.dumps(db.settings(c) | {'tariff': 1000}),))
        c.executemany('INSERT INTO daily VALUES (?,?,?,?,?,?)', [
            ('meter1', '2026-10-01', 100, 86400, 0, 0),
            ('meter1', '2026-10-30', 20, 86400, 0, 0),
            ('meter1', '2026-10-31', 10, 43200, 0, 0),
            ('meter1', '2026-11-01', 999, 86400, 0, 0)])
    login(client)
    data = client.get('/shelly/api/dashboard').json()
    assert data['totals']['month_kwh'] == 130 and data['totals']['month_cost'] == 130000
    assert data['daily_summary']['start_day'] == '2026-10-02'
    assert data['daily_summary']['total_kwh'] == 30
    assert data['daily_summary']['average_kwh'] == 20
    history = client.get('/shelly/api/history?period=30d').json()
    assert history['daily_summary'] == data['daily_summary']
    assert len(history['daily']) == 2


def test_api_empty_has_summary_and_single_reading_stays_unknown(client, monkeypatch):
    monkeypatch.setattr(time, 'time', lambda: NOW)
    login(client)
    for path in ('dashboard', 'history?period=30d'):
        result = client.get('/shelly/api/' + path).json()
        assert result['daily_summary']['average_kwh'] is None
        assert result['daily_summary']['total_cost'] is None
    with db.connect() as c:
        collector.ingest(c, sample(NOW - 10))
        c.execute('UPDATE settings SET value=?', (json.dumps(db.settings(c) | {'tariff': 1000}),))
    summary = client.get('/shelly/api/dashboard').json()['daily_summary']
    assert summary['today_kwh'] is None and summary['today_cost'] is None
