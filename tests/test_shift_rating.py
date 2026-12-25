"""Nilai per shift dan waktu berhenti dari daya meter, hanya SQLite terisolasi."""
import json
import time
from datetime import datetime, timedelta

import pytest

from app import db
from app.energy import TZ
from test_app import client, login  # noqa: F401
from test_production import seed

import app.production_shifts as shifts

RUN, IDLE = 100_000, 5_000
TARGETS = {'efficiency_target_kwh_per_kg': .1, 'efficiency_limit_kwh_per_kg': .15}
DAY = (datetime.now(TZ).date() - timedelta(days=2)).isoformat()
NEXT = (datetime.now(TZ).date() - timedelta(days=1)).isoformat()


@pytest.fixture(autouse=True)
def empty_stop_cache():
    shifts.clear_stop_cache()
    yield
    shifts.clear_stop_cache()


def stamp(clock, day=DAY):
    return int(datetime.fromisoformat(f'{day}T{clock}').replace(tzinfo=TZ).timestamp())


def readings(start, end, idle=(), idle_power=IDLE):
    """(ts, watt) every 30 s; `idle` holds (from, to) stamps with low power."""
    return [(ts, idle_power if any(a <= ts < b for a, b in idle) else RUN) for ts in range(start, end, 30)]


def detect(start, end, *, idle=(), samples=None, **config):
    samples = readings(start, end, idle) if samples is None else samples
    return shifts.detect_stops(samples, start, end, shifts.rating_criteria(config))


def spans(found):
    return [(s['start'], s['end'], s['minutes']) for s in found['stops']]


# --- aturan nilai ----------------------------------------------------------

@pytest.mark.parametrize('ratio,kg,stop,expected', [
    (.1, 800, 60, 'excellent'), (.1001, 800, 60, 'normal'), (.1, 799.9, 60, 'normal'),
    (.1, 800, 60.01, 'normal'), (.15, 5000, 0, 'normal'), (.1501, 5000, 0, 'poor'), (None, 800, 0, None)])
def test_shift_rating_boundaries(ratio, kg, stop, expected):
    assert shifts.shift_rating(ratio, kg, stop, TARGETS) == expected


def test_no_targets_gives_no_rating():
    assert shifts.shift_rating(.05, 900, 0, {}) is None
    assert shifts.shift_rating(.05, 900, 0, {'efficiency_target_kwh_per_kg': .1}) is None


def rated(kg, ratio, rating, stop=0):
    return {'kg': kg, 'kwh': None if ratio is None else kg * ratio, 'kwh_per_kg': ratio,
            'rating': rating, 'stop_minutes': stop}


def test_day_rating_uses_ratio_of_sums_and_every_shift():
    good, fair = rated(1000, .09, 'excellent'), rated(1000, .12, 'normal')
    bad = rated(100, .2, 'poor')
    assert shifts.day_summary([good, good], TARGETS)['rating'] == 'excellent'
    assert shifts.day_summary([good, fair], TARGETS)['rating'] == 'normal'
    assert shifts.day_summary([good, bad], TARGETS)['rating'] == 'normal'  # ratio of sums stays low
    assert shifts.day_summary([bad, fair], TARGETS | {'efficiency_limit_kwh_per_kg': .11})['rating'] == 'poor'
    unreported = rated(1000, None, None) | {'kg': None}
    summary = shifts.day_summary([good, unreported], TARGETS)
    assert summary['rating'] is None and summary['kwh_per_kg'] is None and summary['kg'] == 1000
    assert shifts.day_summary([], TARGETS) == {'rating': None, 'kg': None, 'kwh_per_kg': None, 'stop_minutes': None}


# --- deteksi berhenti ------------------------------------------------------

def test_stop_is_detected_from_low_power():
    idle = (stamp('07:30'), stamp('07:50'))
    found = detect(stamp('07:00'), stamp('09:00'), idle=[idle])
    assert spans(found) == [(*idle, 20)]
    assert found['stop_minutes'] == 20 and found['unobserved_minutes'] == 0


def test_zero_power_counts_as_stopped():
    start, end = stamp('07:00'), stamp('07:30')
    found = detect(start, end, samples=[(ts, 0) for ts in range(start, end, 30)])
    assert spans(found) == [(start, end, 30)]


def test_short_running_spike_is_merged_but_long_run_is_not():
    start, end = stamp('07:00'), stamp('09:00')
    short = [(stamp('07:30'), stamp('07:45')), (stamp('07:49'), stamp('08:00'))]
    assert spans(detect(start, end, idle=short)) == [(stamp('07:30'), stamp('08:00'), 30)]
    long = [(stamp('07:30'), stamp('07:45')), (stamp('07:55'), stamp('08:10'))]
    assert [s[2] for s in spans(detect(start, end, idle=long))] == [15, 15]


def test_stops_below_minimum_duration_are_dropped():
    start, end = stamp('07:00'), stamp('09:00')
    assert detect(start, end, idle=[(stamp('07:30'), stamp('07:39'))])['stops'] == []
    assert detect(start, end, idle=[(stamp('07:30'), stamp('07:40'))])['stop_minutes'] == 10
    assert detect(start, end, idle=[(stamp('07:30'), stamp('07:40'))], stop_min_minutes=11)['stops'] == []


def test_lunch_break_is_subtracted():
    start, end = stamp('07:00'), stamp('19:00')
    idle = (stamp('11:50'), stamp('13:10'))
    assert spans(detect(start, end, idle=[idle])) == [(*idle, 20)]
    inside = detect(start, end, idle=[(stamp('12:10'), stamp('12:50'))])
    assert inside['stops'] == [] and inside['stop_minutes'] == 0


def test_night_break_after_and_across_midnight():
    start, end = stamp('19:00'), stamp('07:00', NEXT)
    idle = (stamp('23:50'), stamp('01:10', NEXT))
    assert spans(detect(start, end, idle=[idle])) == [(*idle, 20)]
    idle = (stamp('23:00'), stamp('01:00', NEXT))
    found = detect(start, end, idle=[idle], break_night_start='23:30', break_night_end='00:30')
    assert spans(found) == [(*idle, 60)]


def test_break_that_started_yesterday_still_applies():
    start, end = stamp('00:00', NEXT), stamp('02:00', NEXT)
    found = detect(start, end, idle=[(start, stamp('01:00', NEXT))],
                   break_night_start='23:30', break_night_end='00:30')
    assert found['stop_minutes'] == 30


def test_data_gap_is_unobserved_not_stopped():
    start, end = stamp('07:00'), stamp('08:40')
    samples = [(ts, IDLE) for a, b in ((start, stamp('07:20')), (stamp('08:20'), end)) for ts in range(a, b, 30)]
    found = detect(start, end, samples=samples)
    assert [s[2] for s in spans(found)] == [19.5, 20]
    assert found['unobserved_minutes'] == 60.5


def test_gaps_at_window_edges_and_no_samples_are_unobserved():
    start, end = stamp('07:00'), stamp('08:00')
    found = detect(start, end, samples=[(ts, RUN) for ts in range(start + 600, end - 600, 30)])
    assert found['unobserved_minutes'] == 20.5 and found['stops'] == []
    empty = detect(start, end, samples=[])
    assert empty == {'stops': [], 'stop_minutes': 0, 'unobserved_minutes': 60}


# --- laporan, endpoint, dan cache ------------------------------------------

def insert_samples(c, rows):
    c.executemany('INSERT INTO samples VALUES (?,?,?,?,?)',
                  [('meter1', ts, power, 0, '{}') for ts, power in rows])


def factory(c, *, targets=TARGETS, day_idle=(('09:00', '09:30'),)):
    """Two finished 12 h shifts from 07:00 two days ago, 1000 kg each."""
    config = seed(c, stamp('05:00')) | targets
    c.execute('UPDATE settings SET value=?', (json.dumps(config),))
    schedule = shifts.create_schedule(c, DAY, '07:00', 2, 'admin', 0, stamp('06:00'))
    c.execute('DELETE FROM energy_intervals')
    c.execute('DELETE FROM samples')
    c.executemany('INSERT INTO energy_intervals VALUES (?,?,?,?)', [
        ('meter1', stamp('07:00'), stamp('19:00'), 90),
        ('meter1', stamp('19:00'), stamp('07:00', NEXT), 100)])
    insert_samples(c, readings(stamp('07:00'), stamp('19:00'),
                               [(stamp(a), stamp(b)) for a, b in day_idle]))
    insert_samples(c, readings(stamp('19:00'), stamp('07:00', NEXT), [(stamp('22:00'), stamp('23:30'))]))
    for number in (1, 2):
        period = shifts.resolve(c, DAY, number, schedule['id'])
        shifts.save(c, period, 1_000_000, 'test', 'web', operator_id=1)
    return config


def get_ratings(client, day=DAY):
    return client.get(f'/shelly/api/production/ratings?day={day}')


def test_endpoint_response_for_viewer(client):
    with db.connect() as c:
        factory(c)
    login(client, 'viewer')
    response = get_ratings(client)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {'day', 'ready', 'criteria', 'rating', 'kg', 'kwh_per_kg', 'stop_minutes',
                         'shifts', 'points', 'breaks', 'history', 'counts'}
    assert body['ready'] and body['day'] == DAY
    assert body['criteria'] == {'target': .1, 'limit': .15, 'min_kg': 800, 'max_stop_minutes': 60,
                                'stop_power_kw': 25, 'stop_min_minutes': 10,
                                'breaks': [['12:00', '13:00'], ['00:00', '01:00']]}
    assert (body['rating'], body['kg'], body['kwh_per_kg'], body['stop_minutes']) == ('normal', 2000, .095, 120)
    first, second = body['shifts']
    assert set(first) == {'start', 'end', 'shift_number', 'kg', 'kwh_per_kg', 'finished', 'in_progress',
                          'status', 'rating', 'stop_minutes', 'unobserved_minutes', 'stops'}
    assert first['rating'] == 'excellent' and second['rating'] == 'normal'
    assert first['stops'] == [{'start': stamp('09:00'), 'end': stamp('09:30'), 'minutes': 30}]
    assert second['stop_minutes'] == 90 and second['unobserved_minutes'] == 0


def test_endpoint_points_breaks_history_and_counts(client):
    with db.connect() as c:
        factory(c)
    login(client)
    body = get_ratings(client).json()
    assert len(body['points']) == 144
    assert body['points'][0] == {'ts': stamp('07:05'), 'kw': 100}
    assert body['breaks'] == [{'start': stamp('12:00'), 'end': stamp('13:00')},
                              {'start': stamp('00:00', NEXT), 'end': stamp('01:00', NEXT)}]
    days = [d['day'] for d in body['history']]
    assert len(days) == 14 and days == sorted(days) and days[-1] == DAY
    assert body['history'][-1]['shifts'][0] == {
        'shift_number': 1, 'start': stamp('07:00'), 'kg': 1000, 'kwh_per_kg': .09,
        'rating': 'excellent', 'stop_minutes': 30}
    assert body['counts'] == {'excellent': 1, 'normal': 1, 'poor': 0}


def test_endpoint_without_targets_is_not_ready(client):
    with db.connect() as c:
        factory(c, targets={})
    login(client)
    body = get_ratings(client).json()
    assert not body['ready'] and body['rating'] is None
    assert body['criteria']['target'] is None and body['criteria']['limit'] is None
    assert [s['rating'] for s in body['shifts']] == [None, None] and body['stop_minutes'] == 120


def test_endpoint_without_meter_is_empty(client):
    login(client)
    body = get_ratings(client).json()
    assert not body['ready']
    assert body['shifts'] == body['points'] == body['history'] == body['breaks'] == []
    assert body['counts'] == {'excellent': 0, 'normal': 0, 'poor': 0}


def test_endpoint_requires_session_and_valid_day(client):
    assert get_ratings(client).status_code == 401
    login(client, 'viewer')
    tomorrow = (datetime.now(TZ).date() + timedelta(days=1)).isoformat()
    old = (datetime.now(TZ).date() - timedelta(days=367)).isoformat()
    assert get_ratings(client, tomorrow).status_code == 400
    assert get_ratings(client, old).status_code == 400
    assert get_ratings(client, 'bukan-tanggal').status_code == 422


def test_running_shift_counts_stops_until_now(client):
    with db.connect() as c:
        config = factory(c, day_idle=(('08:00', '09:00'),))
        c.execute("UPDATE production_hours SET status='cancelled'")
        body = shifts.ratings(c, DAY, config, stamp('09:00'))
    running, later = body['shifts']
    assert running['in_progress'] and running['rating'] is None and running['stop_minutes'] == 60
    assert running['unobserved_minutes'] == 0
    assert later['stop_minutes'] is None and later['unobserved_minutes'] is None and later['stops'] == []
    assert body['stop_minutes'] == 60 and body['rating'] is None


def test_finished_window_is_cached_until_samples_or_criteria_change(client, monkeypatch):
    with db.connect() as c:
        config = factory(c)
        c.execute('DELETE FROM samples WHERE ts>=? AND ts<?', (stamp('09:00'), stamp('09:30')))
        before = shifts.ratings(c, DAY, config, time.time())['shifts'][0]
        assert before['stops'] == [] and before['unobserved_minutes'] == 30.5
        with monkeypatch.context() as patch:
            patch.setattr(shifts, 'detect_stops', lambda *a: pytest.fail('jendela selesai dihitung ulang'))
            assert shifts.ratings(c, DAY, config, time.time())['shifts'][0] == before
        insert_samples(c, [(ts, IDLE) for ts in range(stamp('09:00'), stamp('09:30'), 30)])
        assert shifts.ratings(c, DAY, config, time.time())['shifts'][0]['stop_minutes'] == 30
        lower = shifts.ratings(c, DAY, config | {'stop_power_kw': 4}, time.time())['shifts'][0]
    assert lower['stop_minutes'] == 0


# --- pengaturan ------------------------------------------------------------

def test_settings_defaults_save_and_stale_client(client):
    headers = login(client)
    saved = client.get('/shelly/api/settings').json()
    assert {k: saved[k] for k in shifts.RATING_DEFAULTS} == shifts.RATING_DEFAULTS
    base = {'site_name': 'Pabrik'}
    custom = {'rating_min_kg': 900, 'rating_max_stop_minutes': 0, 'stop_power_kw': 30,
              'stop_min_minutes': 5, 'break_day_start': '11:30', 'break_day_end': '12:30'}
    response = client.put('/shelly/api/settings', json=base | custom, headers=headers)
    assert response.status_code == 200 and response.json()['rating_min_kg'] == 900
    assert client.put('/shelly/api/settings', json=base, headers=headers).status_code == 200
    saved = client.get('/shelly/api/settings').json()
    assert {k: saved[k] for k in custom} == custom and saved['break_night_start'] == '00:00'
    empty = dict.fromkeys(custom)
    assert client.put('/shelly/api/settings', json=base | empty, headers=headers).status_code == 200
    saved = client.get('/shelly/api/settings').json()
    assert saved['rating_min_kg'] == 800 and saved['break_day_start'] == '12:00'


@pytest.mark.parametrize('field,value', [
    ('rating_min_kg', 0), ('rating_min_kg', 1_000_001), ('rating_max_stop_minutes', -1),
    ('rating_max_stop_minutes', 1441), ('stop_power_kw', 0), ('stop_power_kw', 100_001),
    ('stop_min_minutes', 0), ('stop_min_minutes', 241), ('break_day_start', '24:00'),
    ('break_night_end', '1:00'), ('break_day_start', '13:00'), ('break_night_end', '00:00')])
def test_settings_reject_invalid_values(client, field, value):
    headers = login(client)
    response = client.put('/shelly/api/settings', json={'site_name': 'Pabrik', field: value}, headers=headers)
    assert response.status_code == 422


# --- rekap per operator ---------------------------------------------------

RECAP = '/shelly/api/production/operator-recap'


def shared_second_shift(c):
    """Shift 1 by Budi alone; shift 2 by Budi and Santo."""
    from app import production_entries as entries
    config = factory(c)
    c.execute('INSERT INTO production_workers(id,name,active,updated) VALUES (2,?,1,?)', ('Santo', time.time()))
    period = shifts.resolve(c, DAY, 2, shifts.schedules(c)[0]['id'])
    entries.create(c, period, 500_000, 'web:admin', 'web', 'recap-input-key-1', operator_id=2)
    return config


def test_operator_recap_counts_each_shift_once_and_keeps_shared_shifts_apart(client):
    with db.connect() as c:
        config = shared_second_shift(c)
        recap = shifts.operator_recap(c, DAY, DAY, config, time.time())
    alone, shared = recap['groups']
    assert recap['ready'] and recap['unreported_shifts'] == 0
    assert alone == {'operators': ['Budi'], 'shifts': 1, 'entries': 1, 'kg': 1000, 'kg_per_shift': 1000,
                     'measured_shifts': 1, 'kwh': 90, 'kwh_per_kg': .09, 'stop_minutes_per_shift': 30,
                     'counts': {'excellent': 1, 'normal': 0, 'poor': 0}}
    assert (shared['operators'], shared['shifts'], shared['entries']) == (['Budi', 'Santo'], 1, 2)
    assert (shared['kg'], shared['kwh'], shared['stop_minutes_per_shift']) == (1500, 100, 90)
    assert shared['kwh_per_kg'] == pytest.approx(100 / 1500)
    assert shared['counts'] == {'excellent': 0, 'normal': 1, 'poor': 0}


def test_operator_recap_ratio_ignores_shifts_with_incomplete_energy(client):
    with db.connect() as c:
        config = factory(c)
        c.execute('DELETE FROM energy_intervals WHERE start=?', (stamp('19:00'),))
        group, = shifts.operator_recap(c, DAY, DAY, config, time.time())['groups']
    assert (group['shifts'], group['kg'], group['measured_shifts']) == (2, 2000, 1)
    assert group['kwh'] == 90 and group['kwh_per_kg'] == .09


def test_operator_recap_leaves_out_unfinished_and_counts_unreported_shifts(client):
    after_next = (datetime.now(TZ).date()).isoformat()
    with db.connect() as c:
        config = factory(c)
        running = shifts.operator_recap(c, DAY, DAY, config, stamp('20:00'))
        later = shifts.operator_recap(c, DAY, NEXT, config, stamp('07:00', after_next))
    assert [g['shifts'] for g in running['groups']] == [1] and running['unreported_shifts'] == 0
    assert [g['shifts'] for g in later['groups']] == [2] and later['unreported_shifts'] == 2


def test_operator_recap_endpoint_range_access_and_csv(client):
    import csv
    import io
    assert client.get(RECAP).status_code == 401 and client.get(RECAP + '/export').status_code == 401
    with db.connect() as c:
        shared_second_shift(c)
    login(client, 'viewer')
    span = f'?start_day={DAY}&end_day={DAY}'
    body = client.get(RECAP + span).json()
    assert (body['start_day'], body['end_day'], len(body['groups'])) == (DAY, DAY, 2)
    assert client.get(RECAP).status_code == 200
    today = datetime.now(TZ).date()
    for bad in ((NEXT, DAY), (DAY, (today + timedelta(days=1)).isoformat()), ((today - timedelta(days=92)).isoformat(), today.isoformat())):
        assert client.get(f'{RECAP}?start_day={bad[0]}&end_day={bad[1]}').status_code == 400
    rows = list(csv.DictReader(io.StringIO(client.get(RECAP + '/export' + span).text.lstrip(chr(0xFEFF)))))
    assert [r['operator'] for r in rows] == ['Budi', 'Budi + Santo']
    assert (rows[0]['jumlah_shift'], rows[0]['kwh'], rows[0]['excellent']) == ('1', '90.0', '1')


def test_operator_recap_without_meter_is_not_ready(client):
    login(client)
    body = client.get(RECAP).json()
    assert not body['ready'] and body['groups'] == []
