import csv
import io
import json
import time
from datetime import datetime

import pytest

from app import collector, db, monthly
from app.energy import TZ, period_totals
from app.main import app
from asgi_client import asgi_client
from test_app import client, login, sample  # noqa: F401


TOU = db.DEFAULT_SETTINGS | {'tariff_mode': 'tou', 'tariff_lwbp': 1000, 'tariff_wbp': 2000,
                             'wbp_start': '17:00', 'wbp_end': '22:00'}
FLAT = db.DEFAULT_SETTINGS | {'tariff': 1500}


def ts(clock, day='2026-09-16'):
    return datetime.fromisoformat(day + 'T' + clock).replace(tzinfo=TZ).timestamp()


def recap(c, config, now, device='meter1'):
    rows = c.execute('SELECT * FROM daily WHERE device=? ORDER BY day', (device,)).fetchall()
    return monthly.recap(c, device, rows, now, config)


def add_day(c, day, kwh, seconds, estimated=0, resets=0):
    c.execute('INSERT INTO daily VALUES (?,?,?,?,?,?)', ('meter1', day, kwh, seconds, estimated, resets))


def test_month_list_spans_gaps_counts_and_statuses(client):
    with db.connect() as c:
        add_day(c, '2026-09-16', 10, 86400)          # complete
        add_day(c, '2026-09-17', 5, 43200, 3600)     # partial day
        add_day(c, '2026-10-01', 3, 86400, resets=2) # resets, no other October data
        rows = recap(c, FLAT, ts('12:00:00', '2026-11-05'))
    assert [m['month'] for m in rows] == ['2026-09', '2026-10', '2026-11']
    september = rows[0]
    assert september['recorded_days'] == 2 and september['complete_days'] == 1
    assert september['partial_days'] == 1 and september['missing_days'] == 28
    assert september['kwh'] == 15 and september['cost'] == 15 * 1500
    october = rows[1]
    assert october['recorded_days'] == 1 and october['resets'] == 2
    assert october['missing_days'] == 30 and october['kwh'] == 3
    # Reset days are never complete 24-hour days.
    assert october['complete_days'] == 0 and october['partial_days'] == 1
    assert october['coverage'] == pytest.approx(100 / 31, abs=.01)
    november = rows[2]
    assert november['ongoing'] and november['recorded_days'] == 0
    assert november['missing_days'] == 5 and november['kwh'] == 0 and november['coverage'] == 0
    # An empty month keeps the contract: cost 0, not a pricing failure.
    assert november['cost'] == 0 and november['priced_days'] == 0


def test_month_roll_overs_onto_the_next_year(client):
    with db.connect() as c:
        add_day(c, '2025-12-31', 4, 86400)
        add_day(c, '2026-01-02', 6, 86400)
        rows = recap(c, FLAT, ts('12:00:00', '2026-01-15'))
    assert [m['month'] for m in rows] == ['2025-12', '2026-01']
    assert rows[0]['kwh'] == 4 and rows[0]['cost'] == 6000 and rows[0]['missing_days'] == 30
    assert rows[1]['ongoing'] and rows[1]['missing_days'] == 14 and rows[1]['cost'] == 9000


def test_unconfigured_tariff_stays_unpriced_but_energy_is_kept(client):
    with db.connect() as c:
        add_day(c, '2026-09-16', 10, 3600)
        [entry] = recap(c, FLAT | {'tariff': None}, ts('12:00:00', '2026-09-16'))
    assert entry['kwh'] == 10 and entry['cost'] is None
    assert entry['priced_days'] is None and entry['unpriced_days'] is None
    assert all(entry[key] is None for key in ('lwbp_kwh', 'wbp_kwh', 'lwbp_cost', 'wbp_cost'))


def test_tou_missing_time_detail_is_counted_not_priced(client):
    with db.connect() as c:
        # A daily row with no ledger detail: kW is known, its split is not.
        add_day(c, '2026-09-16', 10, 3600)
        [entry] = recap(c, TOU, ts('12:00:00', '2026-09-16'))
    assert entry['kwh'] == 10 and entry['cost'] is None
    assert entry['unpriced_days'] == 1 and entry['priced_days'] == 0
    assert entry['tariff_unknown_kwh'] == 10 and entry['tariff_unknown_seconds'] == 3600
    assert entry['lwbp_kwh'] == 0 and entry['wbp_kwh'] == 0


def at(clock, day=None):
    return ts(clock, day or datetime.now(TZ).date().isoformat())


def test_tou_priced_month_matches_current_month_totals(client):
    day = datetime.now(TZ).date().isoformat()
    with db.connect() as c:
        collector.ingest(c, sample(ts('16:00:00', day), 0))
        collector.ingest(c, sample(ts('18:00:00', day), 2000))
        entries = recap(c, TOU, at('19:07:00'))
        rows = [dict(row) for row in c.execute('SELECT * FROM daily WHERE device=? ORDER BY day', ('meter1',)).fetchall()]
    tail = entries[-1]
    assert tail['ongoing'] and tail['month'] == day[:7]
    # Parity with the dashboard's own month-to-date math for the same inputs.
    totals = period_totals(rows, at('19:07:00'), None)
    assert tail['kwh'] == pytest.approx(totals['month_kwh'])
    assert tail['cost'] == pytest.approx(3000)
    assert tail['lwbp_kwh'] + tail['wbp_kwh'] == pytest.approx(totals['month_kwh'])
    assert tail['lwbp_cost'] + tail['wbp_cost'] == pytest.approx(3000)
    assert tail['unpriced_days'] == 0 and tail['resets'] == 0
    assert tail['coverage'] == pytest.approx(totals['month_coverage'])
    assert tail['estimated_seconds'] == pytest.approx(totals['month_estimated_seconds'])
    # Both the daily estimate and the tariff-estimate apply here (interval > 5 min).
    assert tail['estimated_seconds'] == pytest.approx(7200)
    assert tail['tariff_estimated_seconds'] == pytest.approx(7200)


def test_monthly_endpoint_and_csv_export(client):
    headers = login(client)
    day = datetime.now(TZ).date().isoformat()
    with db.connect() as c:
        collector.ingest(c, sample(ts('16:00:00', day), 0))
        collector.ingest(c, sample(ts('18:00:00', day), 2000))
    assert client.put('/shelly/api/settings', json={'site_name': 'Test', 'tariff': 1500}, headers=headers).status_code == 200
    data = client.get('/shelly/api/monthly', headers=headers).json()
    assert data['billing']['configured'] is True and data['billing']['tariff_mode'] == 'flat'
    months = data['months']
    assert months and months[-1]['ongoing'] and months[-1]['kwh'] == pytest.approx(2)
    assert months[-1]['cost'] == pytest.approx(3000) and months[-1]['unpriced_days'] == 0
    text = client.get('/shelly/api/monthly/export', headers=headers).text.lstrip('\ufeff')
    results = list(csv.DictReader(io.StringIO(text)))
    assert len(results) == len(months)
    assert results[-1]['bulan_WIB'] == day[:7] and results[-1]['bulan_berjalan'] == 'ya'
    assert float(results[-1]['energi_kWh']) == pytest.approx(2)
    assert float(results[-1]['biaya_energi_Rp']) == pytest.approx(3000)
    assert results[-1]['mode_tarif'] == 'flat' and results[-1]['LWBP_kWh'] == ''
    assert float(results[-1]['cakupan_persen']) == pytest.approx(months[-1]['coverage'], abs=.05)


def test_monthly_device_selection_and_access(client):
    admin = login(client)
    day = datetime.now(TZ).date().isoformat()
    with db.connect() as c:
        collector.ingest(c, sample(ts('16:00:00', day), 0))
    assert client.get('/shelly/api/monthly?device=ghost', headers=admin).status_code == 404
    with asgi_client(app, base_url='https://suryakita.biz.id') as fresh:
        assert fresh.get('/shelly/api/monthly').status_code == 401
    viewer = login(client, 'viewer')
    assert client.get('/shelly/api/monthly', headers=viewer).status_code == 200
    with db.connect() as c:
        c.execute('DELETE FROM daily')
    data = client.get('/shelly/api/monthly', headers=admin).json()
    assert data['months'] == [] and data['billing']['timezone'] == 'Asia/Jakarta'
    export = client.get('/shelly/api/monthly/export', headers=admin).text.lstrip('\ufeff')
    assert list(csv.DictReader(io.StringIO(export))) == []


def test_monthly_recap_never_invents_months(client):
    with db.connect() as c:
        assert recap(c, FLAT, ts('12:00:00', '2026-09-16')) == []
        # A clock jump backwards cannot loop the generator.
        add_day(c, '2031-01-01', 1, 3600)
        assert recap(c, FLAT, ts('12:00:00', '2026-09-16')) == []


def test_startup_warmup_fills_caches_for_the_first_visit(client, monkeypatch):
    from app import billing, main, production
    from test_daily_production import AFTER_DAY, DAY, factory

    with db.connect() as c:
        config = factory(c) | {'tariff_mode': 'tou', 'tariff_lwbp': 1000, 'tariff_wbp': 2000,
                               'wbp_start': '17:00', 'wbp_end': '22:00'}
        c.execute('UPDATE settings SET value=? WHERE id=1', (json.dumps(config),))
        c.execute('DELETE FROM daily')
        c.execute('INSERT INTO daily VALUES (?,?,?,?,?,?)', ('meter1', DAY, 170, 61200, 0, 0))
    billing.clear_day_cache()
    production.clear_interval_cache()
    monkeypatch.setattr(time, 'time', lambda: AFTER_DAY)
    main.warm_monthly_cache()

    def cold(*args):
        raise AssertionError('kunjungan pertama masih menghitung dari awal')
    monkeypatch.setattr(billing, '_day_parts', cold)
    monkeypatch.setattr(production, '_interval_parts', cold)
    login(client, 'viewer')
    month = client.get('/shelly/api/monthly?device=meter1').json()['months'][0]
    assert month['production']['kwh_per_kg'] == .12
