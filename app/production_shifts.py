"""Versioned factory shifts in WIB. No default schedule or fabricated hourly kg."""
import calendar
import re
import time
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta
from itertools import groupby
from statistics import median
from threading import Lock

from . import billing, production, production_items
from .energy import TZ

Error = production.ProductionError


def schedules(c):
    return [dict(r) for r in c.execute('SELECT * FROM production_shift_schedules ORDER BY effective_start')]


def midnight(day):
    try:
        if not isinstance(day, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
            raise ValueError()
        return int(datetime.combine(date.fromisoformat(day), datetime.min.time(), TZ).timestamp())
    except (TypeError, ValueError, OverflowError):
        raise Error('Tanggal tidak valid. Gunakan YYYY-MM-DD.')


def create_schedule(c, day, start_time, shift_count, actor, expected_revision, now=None):
    """Append only, inside caller's BEGIN IMMEDIATE. A new schedule never rewrites history."""
    now = time.time() if now is None else now
    if type(shift_count) is not int or shift_count not in (2, 3):
        raise Error('Pilih 2 shift × 12 jam atau 3 shift × 8 jam.')
    if not isinstance(start_time,str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',start_time):
        raise Error('Jam mulai harus HH:MM WIB, misalnya 06:30.')
    minutes = int(start_time[:2])*60 + int(start_time[3:])
    start = midnight(day) + minutes*60
    if not now - 365*86400 <= start <= now + 366*86400:
        raise Error('Tanggal mulai dibatasi 365 hari ke belakang sampai 366 hari ke depan.')
    previous = c.execute('SELECT * FROM production_shift_schedules ORDER BY effective_start DESC LIMIT 1').fetchone()
    if type(expected_revision) is not int or expected_revision != (previous['id'] if previous else 0):
        raise Error('Jadwal sudah berubah. Muat ulang sebelum menyimpan.')
    if previous:
        if start <= previous['effective_start'] or start <= now:
            raise Error('Perubahan jadwal harus berlaku di masa depan, setelah jadwal terakhir.')
        duration=86400//previous['shift_count']
        if (start-previous['effective_start']) % duration:
            raise Error('Jam baru harus tepat pada batas akhir shift jadwal sebelumnya; tidak boleh memotong shift atau membuat celah.')
    if (c.execute('SELECT 1 FROM production_hours WHERE period_end>? LIMIT 1',(start,)).fetchone()
            or c.execute('SELECT 1 FROM production_shift_entries WHERE period_end>? LIMIT 1',(start,)).fetchone()):
        raise Error('Sudah ada laporan pada atau melewati waktu mulai ini. Pilih waktu setelah laporan terakhir.')
    sid=c.execute('INSERT INTO production_shift_schedules(effective_start,shift_count,start_minute,actor,created) VALUES (?,?,?,?,?)',
                  (start,shift_count,minutes,actor,now)).lastrowid
    return dict(c.execute('SELECT * FROM production_shift_schedules WHERE id=?',(sid,)).fetchone())


def periods(c, day):
    base=midnight(day)
    result=[]
    versions=schedules(c)
    for i,s in enumerate(versions):
        limit=versions[i+1]['effective_start'] if i+1<len(versions) else float('inf')
        duration=86400//s['shift_count']
        # Calendar starting date, including a later-numbered shift whose cycle
        # began yesterday (e.g. Shift 1 at20:00, Shift 2 at08:00 today).
        for anchor in (base-86400+s['start_minute']*60, base+s['start_minute']*60):
            for index in range(s['shift_count']):
                start=anchor+index*duration
                if base <= start < base+86400 and s['effective_start'] <= start and start+duration <= limit:
                    result.append({'start':start,'end':start+duration,'day':day,'schedule_id':s['id'],
                                   'shift_number':index+1,'shift_count':s['shift_count'],'kind':'shift'})
    return sorted(result,key=lambda r:r['start'])


def active(c, stamp):
    return bool(c.execute('SELECT 1 FROM production_shift_schedules WHERE effective_start<=? LIMIT 1',(stamp,)).fetchone())


def previous_completed(c, sent_at):
    local=datetime.fromtimestamp(sent_at,TZ).date()
    candidates=[p for offset in range(3) for p in periods(c,(local-timedelta(days=offset)).isoformat()) if p['end']<=sent_at]
    if not candidates:
        raise Error('Belum ada shift yang selesai. Periksa jadwal di website atau gunakan Ubah periode untuk laporan lama.')
    return max(candidates,key=lambda p:p['end'])


def current(c, sent_at):
    """Half-open shift at message time; overnight shifts retain their start date."""
    local = datetime.fromtimestamp(sent_at, TZ).date()
    for offset in (0, 1):
        for p in periods(c, (local - timedelta(days=offset)).isoformat()):
            if p['start'] <= sent_at < p['end']:
                return p
    raise Error('Belum ada shift yang berjalan pada waktu pesan. Periksa jadwal atau gunakan /periode untuk laporan lama.')


def resolve(c, day, shift_number, schedule_id, now=None, *, allow_running=False):
    now=time.time() if now is None else now
    if type(shift_number) is not int or type(schedule_id) is not int:
        raise Error('Pilih shift dan jadwal yang valid.')
    p=next((p for p in periods(c,day) if p['shift_number']==shift_number and p['schedule_id']==schedule_id),None)
    if not p:
        raise Error('Jadwal periode berubah atau tidak ditemukan. Pilih tanggal/shift kembali.')
    if allow_running:
        if p['start'] > now:
            raise Error('Shift belum dimulai. Pilih shift yang sudah mulai.')
    elif p['end'] > now:
        raise Error('Hanya shift yang sudah selesai yang boleh dilaporkan.')
    if p['start']<now-366*86400:
        raise Error('Input dibatasi sampai 365 hari ke belakang.')
    return p


def save(c, period, grams, actor, source, reason='', expected_version=0, now=None, *, operator_id=None, items=None):
    now=time.time() if now is None else now
    p=resolve(c,period['day'],period['shift_number'],period['schedule_id'],now)
    if any(p[k]!=period[k] for k in ('start','end')):
        raise Error('Jadwal periode berubah. Pilih shift kembali.')
    return production._save_period(c,p['start'],p['end'],grams,actor,source,reason,expected_version,now,
                                   operator_id=operator_id,schedule_id=p['schedule_id'],
                                   shift_number=p['shift_number'],operational_day=p['day'],items=items)


def report(c, day, config, days=1, now=None, *, include_legacy=True):
    from . import production_entries as entries
    now=time.time() if now is None else now
    base=midnight(day)
    current_device=None
    try:current_device=production.device_for_factory(c)
    except Error:pass
    periods_by_start={p['start']:p for offset in range(days)
                      for p in periods(c,datetime.fromtimestamp(base+offset*86400,TZ).date().isoformat())}
    # Pre-activation hours remain explicit missing/backfill slots, including
    # transition days and ranges that straddle the first schedule.
    first=c.execute('SELECT MIN(effective_start) FROM production_shift_schedules').fetchone()[0]
    for start in range(base,base+days*86400,3600):
        if start < now and (first is None or start+3600 <= first):
            periods_by_start[start]={'start':start,'end':start+3600,
                'day':datetime.fromtimestamp(start,TZ).date().isoformat(),'kind':'hourly',
                'schedule_id':None,'shift_number':None}
    # Legacy records on transition days are preserved in totals, never inferred as shifts.
    records=c.execute('SELECT * FROM production_hours WHERE (schedule_id IS NULL AND start>=? AND start<?) OR (schedule_id IS NOT NULL AND operational_day>=? AND operational_day<?)',
                      (base,base+days*86400,day,datetime.fromtimestamp(base+days*86400,TZ).date().isoformat())).fetchall()
    by_start={r['start']:r for r in records}
    for r in records:
        periods_by_start[r['start']]={'start':r['start'],'end':r['period_end'],
            'day':r['operational_day'] or datetime.fromtimestamp(r['start'],TZ).date().isoformat(),
            'kind':'shift' if r['schedule_id'] else 'hourly','schedule_id':r['schedule_id'],'shift_number':r['shift_number']}
    additions, entry_lines = {}, {}
    for line in c.execute('''SELECT i.entry_id,i.item_id,i.item_name,i.grams FROM production_entry_items i
            JOIN production_shift_entries e ON e.id=i.entry_id WHERE e.start>=? AND e.start<? ORDER BY i.entry_id,i.position''',
            (base,base+days*86400)):
        entry_lines.setdefault(line['entry_id'],[]).append({k:line[k] for k in ('item_id','item_name','grams')})
    for record in c.execute('SELECT * FROM production_shift_entries WHERE start>=? AND start<? ORDER BY id', (base,base+days*86400)):
        record = dict(record)
        record['items'] = entry_lines.get(record['id'],[])
        additions.setdefault(record['start'],[]).append(record)
    rows=[]
    for p in sorted(periods_by_start.values(),key=lambda p:p['start']):
        if not include_legacy and p['kind'] != 'shift':
            continue
        record=by_start.get(p['start'])
        inputs = additions.get(p['start'], [])
        device=record['device'] if record else inputs[0]['device'] if inputs else current_device
        energy=production.interval_energy(c,device,p['start'],p['end'],config)
        cancelled=bool(record and record['status']=='cancelled')
        kg=record['grams']/1000 if record and not cancelled else None
        aggregate = None
        if inputs:
            contributions = inputs + ([{**dict(record),'items':production_items.record_lines(c,p['start'])}] if record else [])
            aggregate = entries.aggregate(contributions)
            kg = aggregate['kg']
        finished=p['end']<=now
        rows.append({**p,'hour':datetime.fromtimestamp(p['start'],TZ).hour,'finished':finished,
                     'in_progress':p['start']<=now<p['end'],'can_input':finished and not cancelled,'kg':kg,
                     'status':record['status'] if record else 'missing',
                     'items':production_items.record_lines(c,p['start']) if record else [],
                     **{k:record[k] if record else None for k in ('actor','source','updated','operator_id','operator_name','reported_by')},
                     'version':record['version'] if record else 0,'device':device,**energy,
                     **production.metrics(kg,energy['kwh'],energy['cost'],energy['complete'] and finished)})
        rows[-1]['entry_count'] = int(kg is not None)
        rows[-1]['legacy_version'] = record['version'] if record else 0
        if p['kind'] == 'shift':
            rows[-1]['can_input'] = p['start'] <= now
        if aggregate:
            rows[-1].update(aggregate)
            rows[-1].update(production.metrics(kg,energy['kwh'],energy['cost'],energy['complete'] and finished))
    from . import production_historical as historical
    historical_rows, unmapped = historical.report_rows(c,base,days,config,now) if not include_legacy else ([],0)
    rows = sorted(rows + historical_rows,key=lambda r:r['start'])
    return {'day':day,'mode':'shift','rows':rows,'summary':summarize(rows),'meter':current_device,
            'historical_notice':historical.NOTICE if historical_rows or unmapped else None,
            'historical_unmapped_inputs':unmapped,
            'scope':'Listrik seluruh pabrik / kg pelet jadi baik','billing':billing.tariff_info(config)}


def summarize(rows):
    """Ratio of sums over reported periods only; shared by Produksi and Histori."""
    reported=[r for r in rows if r['kg'] is not None]
    kg=sum(r['kg'] for r in reported)
    kwh=sum(r['kwh'] for r in reported) if all(r['kwh'] is not None for r in reported) else None
    complete=bool(reported) and all(r['complete'] and r['finished'] for r in reported)
    cost=sum(r['cost'] for r in reported) if complete and all(r['cost'] is not None for r in reported) else None
    return {'kg':kg,'kwh':kwh,'cost':cost,'complete':complete,'reported_periods':len(reported),
            'in_progress_periods':sum(bool(r.get('in_progress')) for r in reported),
            'missing_periods':sum(r['finished'] and r['status']=='missing' for r in rows),
            'cancelled_periods':sum(r['status']=='cancelled' for r in rows),
            **production.metrics(kg if reported else None,kwh,cost,complete)}


# --- kg hasil produksi untuk Histori harian dan rekap bulanan -------------
# Harian memakai hari produksi (tanggal mulai shift) dan energi dari jendela
# shift itu sendiri, sama dengan halaman Produksi, sehingga shift malam yang
# melewati tengah malam tidak dibagi dengan kWh hari kalender yang salah.
# Rasio harian hanya diberikan bila setiap shift hari itu sudah selesai,
# dilaporkan, tidak dibatalkan, dan energinya lengkap. Bulanan memakai energi
# dan kg dari shift yang selesai dan dilaporkan saja, sama dengan rasio total
# halaman Produksi; shift libur atau tanpa laporan tidak ikut di kedua sisi.

HISTORY_SCOPE = 'Listrik seluruh pabrik / kg pelet jadi baik'


def efficiency_targets(config):
    """Admin-set kWh/kg thresholds, or None while either one is unset."""
    target = config.get('efficiency_target_kwh_per_kg')
    limit = config.get('efficiency_limit_kwh_per_kg')
    return {'target': target, 'limit': limit} if target is not None and limit is not None else None


def efficiency_rating(kwh_per_kg, config):
    """efficient ≤ target < attention ≤ limit < wasteful; None without a ratio or targets."""
    targets = efficiency_targets(config)
    if kwh_per_kg is None or targets is None:
        return None
    if kwh_per_kg <= targets['target']:
        return 'efficient'
    return 'attention' if kwh_per_kg <= targets['limit'] else 'wasteful'


def history_factory_meter(c, device):
    """Production ratios are only meaningful on the factory meter."""
    try:
        return production.device_for_factory(c) == device
    except production.ProductionError:
        return False


def history_day_summary(rows, config):
    summary = summarize(rows)
    reported = summary['reported_periods']
    open_periods = sum(not r['finished'] for r in rows)
    ready = (summary['complete'] and not summary['missing_periods'] and not summary['cancelled_periods']
             and not summary['in_progress_periods'] and not open_periods)
    return {
        'kg': summary['kg'] if reported else None,
        'kwh': summary['kwh'] if reported else None,
        'cost': summary['cost'] if reported else None,
        'period_count': len(rows), 'reported_periods': reported,
        'missing_periods': summary['missing_periods'], 'open_periods': open_periods,
        'ratio_ready': ready,
        'rp_per_kg': summary['rp_per_kg'] if ready else None,
        'kwh_per_kg': summary['kwh_per_kg'] if ready else None,
        'rating': efficiency_rating(summary['kwh_per_kg'] if ready else None, config),
    }


def history_by_day(c, device, start_day, end_day, config, now):
    """{operational_day: summary} for days that have shifts or reports."""
    if not history_factory_meter(c, device):
        return {}
    days = (date.fromisoformat(end_day) - date.fromisoformat(start_day)).days + 1
    # Shift view only: pre-schedule hourly slots would count as "missing" forever;
    # legacy hourly inputs still appear through the historical 07/19 shift recap.
    result = report(c, start_day, config, days=days, now=now, include_legacy=False)
    grouped = {}
    for row in result['rows']:
        if start_day <= row['day'] <= end_day:
            grouped.setdefault(row['day'], []).append(row)
    return {day: history_day_summary(rows, config) for day, rows in grouped.items()}


def _month_kg(c):
    """Active kg per month of operational day, from shift entries and legacy reports."""
    totals = {}
    queries = (
        "SELECT substr(operational_day,1,7) AS month, SUM(grams) AS grams, COUNT(DISTINCT start) AS periods "
        "FROM production_shift_entries WHERE status='active' GROUP BY 1",
        "SELECT substr(COALESCE(operational_day, date(start,'unixepoch','+7 hours')),1,7) AS month, "
        "SUM(grams) AS grams, COUNT(DISTINCT CASE WHEN schedule_id IS NOT NULL THEN start END) AS periods "
        "FROM production_hours WHERE status='active' GROUP BY 1",
    )
    for query in queries:
        for row in c.execute(query):
            current = totals.get(row['month'], {'grams': 0, 'periods': 0})
            totals[row['month']] = {'grams': current['grams'] + row['grams'],
                                    'periods': current['periods'] + row['periods']}
    return totals


def _reported_shifts(c, month):
    """[{start, end, kg}] for every shift of the month with an active report."""
    rows = c.execute(
        "SELECT start, MAX(period_end) AS period_end, SUM(grams) AS grams FROM ("
        "SELECT start, period_end, grams FROM production_shift_entries "
        "WHERE status='active' AND substr(operational_day,1,7)=? "
        "UNION ALL SELECT start, period_end, grams FROM production_hours "
        "WHERE status='active' AND schedule_id IS NOT NULL AND substr(operational_day,1,7)=?) "
        "GROUP BY start ORDER BY start", (month, month)).fetchall()
    return [{'start': r['start'], 'end': r['period_end'], 'kg': r['grams'] / 1000} for r in rows]


def _finished_shifts(c, month, now):
    year, number = int(month[:4]), int(month[5:7])
    today = datetime.fromtimestamp(now, TZ).date()
    starts = set()
    for offset in range(calendar.monthrange(year, number)[1]):
        day = date(year, number, 1) + timedelta(days=offset)
        if day > today:
            break
        starts.update(p['start'] for p in periods(c, day.isoformat()) if p['end'] <= now)
    return starts


def _month_ratio(c, device, reported, now, config):
    """Ratio of sums over finished, reported shifts whose energy is complete.

    Each shift brings its own energy window, so holidays and unreported shifts
    are left out of both sides instead of inflating Rp/kg.
    """
    finished = [s for s in reported if s['end'] <= now]
    measured = [s | production.interval_energy(c, device, s['start'], s['end'], config) for s in finished]
    usable = [s for s in measured if s['complete']]
    kg, kwh = sum(s['kg'] for s in usable), sum(s['kwh'] for s in usable)
    priced = bool(usable) and all(s['cost'] is not None for s in usable)
    cost = sum(s['cost'] for s in usable) if priced else None
    ratio = production.metrics(kg, kwh, cost, bool(usable))
    return {'ratio_ready': bool(kg), 'ratio_shifts': len(usable),
            'rp_per_kg': ratio['rp_per_kg'], 'kwh_per_kg': ratio['kwh_per_kg']}


def _month_counts(kg_row, expected, reported):
    """Month kg, and how many of the finished shifts have a report."""
    reported_starts = {s['start'] for s in reported}
    return {
        'kg': kg_row['grams'] / 1000 if kg_row else None,
        'expected_shifts': len(expected),
        'reported_shifts': len(expected & reported_starts),
        'missing_shifts': len(expected - reported_starts),
    }


def month_total(c, now):
    """Running WIB month: reported kg and shift counts; no ratio, so no factory meter needed."""
    month = datetime.fromtimestamp(now, TZ).strftime('%Y-%m')
    counts = _month_counts(_month_kg(c).get(month), _finished_shifts(c, month, now), _reported_shifts(c, month))
    return {'month': month, **counts}


def history_month_summary(c, device, month, kg_row, now, config):
    """Month kg and shift counts, with ratios from the reported shifts only."""
    expected = _finished_shifts(c, month, now)
    reported = _reported_shifts(c, month)
    ratio = _month_ratio(c, device, reported, now, config)
    return {
        **_month_counts(kg_row, expected, reported),
        **ratio,
        'rating': efficiency_rating(ratio['kwh_per_kg'], config),
    }


def history_months(c, device, months, now, config):
    """New month rows with a 'production' block; never mutates the input rows."""
    if not history_factory_meter(c, device):
        return [m | {'production': None} for m in months]
    kg = _month_kg(c)
    return [m | {'production': history_month_summary(c, device, m['month'], kg.get(m['month']), now, config)} for m in months]


# --- nilai per shift dan waktu berhenti ----------------------------------
# Berhenti dibaca dari daya meter pabrik. Bongkar, perbaikan, dan mati listrik
# dihitung apa adanya; hanya jam istirahat yang dikecualikan. Rentang tanpa
# sampel tidak dianggap berhenti, hanya dilaporkan sebagai tidak teramati.

RATING_DEFAULTS = {
    'rating_min_kg': 800, 'rating_max_stop_minutes': 60,
    'stop_power_kw': 25, 'stop_min_minutes': 10,
    'break_day_start': '12:00', 'break_day_end': '13:00',
    'break_night_start': '00:00', 'break_night_end': '01:00',
}
BREAK_NAMES = ('day', 'night')
MEDIAN_HALF_WINDOW = 150
MAX_SAMPLE_GAP = 300
MIN_RUNNING_SECONDS = 300
POINT_SECONDS = 600
RATING_DAYS = 14
STOP_CACHE_LIMIT = 2000
_stop_cache = {}
_stop_cache_lock = Lock()


def rating_criteria(config):
    """Effective criteria: a missing or empty setting falls back to its default."""
    return {k: default if config.get(k) is None else config[k] for k, default in RATING_DEFAULTS.items()}


def shift_rating(kwh_per_kg, kg, stop_minutes, config):
    """'excellent' | 'normal' | 'poor'; None without a ratio or targets."""
    targets = efficiency_targets(config)
    if kwh_per_kg is None or targets is None:
        return None
    if kwh_per_kg > targets['limit']:
        return 'poor'
    criteria = rating_criteria(config)
    excellent = (kwh_per_kg <= targets['target'] and kg >= criteria['rating_min_kg']
                 and stop_minutes <= criteria['rating_max_stop_minutes'])
    return 'excellent' if excellent else 'normal'


def day_summary(rated, config):
    """Day totals; the ratio and rating need every shift of the day to have one."""
    kg = [s['kg'] for s in rated if s['kg'] is not None]
    stops = [s['stop_minutes'] for s in rated if s['stop_minutes'] is not None]
    complete = bool(rated) and all(s['kwh_per_kg'] is not None for s in rated)
    ratio = sum(s['kwh'] for s in rated) / sum(kg) if complete else None
    rating = None
    if complete and all(s['rating'] is not None for s in rated):
        if ratio > efficiency_targets(config)['limit']:
            rating = 'poor'
        else:
            rating = 'excellent' if all(s['rating'] == 'excellent' for s in rated) else 'normal'
    return {'rating': rating, 'kg': sum(kg) if kg else None, 'kwh_per_kg': ratio,
            'stop_minutes': sum(stops) if stops else None}


def _clock_seconds(text):
    return int(text[:2]) * 3600 + int(text[3:]) * 60


def _union(spans):
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def break_intervals(start, end, criteria):
    """Break time inside [start, end) as disjoint spans; a break may cross midnight."""
    first = datetime.fromtimestamp(start, TZ).date() - timedelta(days=1)
    last = datetime.fromtimestamp(end, TZ).date()
    spans = []
    for offset in range((last - first).days + 1):
        base = midnight((first + timedelta(days=offset)).isoformat())
        for name in BREAK_NAMES:
            a = base + _clock_seconds(criteria[f'break_{name}_start'])
            b = base + _clock_seconds(criteria[f'break_{name}_end'])
            b = b if b > a else b + 86400
            if max(a, start) < min(b, end):
                spans.append((max(a, start), min(b, end)))
    return _union(spans)


def _stopped_flags(samples, start, end, threshold):
    """[(ts, stopped)] inside the window, judged by the median of nearby samples."""
    times = [ts for ts, _ in samples]
    flags = []
    for index in range(bisect_left(times, start), bisect_left(times, end)):
        low = bisect_left(times, times[index] - MEDIAN_HALF_WINDOW)
        high = bisect_right(times, times[index] + MEDIAN_HALF_WINDOW)
        flags.append((times[index], median(power for _, power in samples[low:high]) < threshold))
    return flags


def _observed_blocks(flags, start, end):
    """Gap-free runs of (from, to, stopped) segments, and the seconds nobody saw."""
    if not flags:
        return [], end - start
    head = flags[0][0] - start
    cursor, unobserved = (flags[0][0], head) if head > MAX_SAMPLE_GAP else (start, 0)
    blocks, block = [], []
    for (ts, stopped), following in zip(flags, [t for t, _ in flags[1:]] + [end]):
        if following - ts > MAX_SAMPLE_GAP:
            blocks.append(block + [(cursor, ts, stopped)])
            block, unobserved = [], unobserved + following - ts
        else:
            block.append((cursor, following, stopped))
        cursor = following
    return blocks + [block], unobserved


def _coalesce(segments):
    """Join neighbouring segments that share a state."""
    joined = []
    for stopped, group in groupby(segments, key=lambda s: s[2]):
        items = list(group)
        joined.append((items[0][0], items[-1][1], stopped))
    return joined


def _bridge_short_runs(segments):
    """A brief spike between two stops belongs to the same stop."""
    last = len(segments) - 1
    return _coalesce((a, b, stopped or (0 < i < last and b - a < MIN_RUNNING_SECONDS))
                     for i, (a, b, stopped) in enumerate(segments))


def detect_stops(samples, start, end, criteria):
    """Pure: time-sorted (ts, watt) samples to the stops inside [start, end)."""
    flags = _stopped_flags(samples, start, end, criteria['stop_power_kw'] * 1000)
    blocks, unobserved = _observed_blocks(flags, start, end)
    breaks = break_intervals(start, end, criteria)
    minimum = criteria['stop_min_minutes'] * 60
    stops = []
    for block in blocks:
        for a, b, stopped in _bridge_short_runs(_coalesce(block)):
            if not stopped or b - a < minimum:
                continue
            net = b - a - sum(max(0, min(b, y) - max(a, x)) for x, y in breaks)
            if net > 0:
                stops.append({'start': a, 'end': b, 'minutes': net / 60})
    return {'stops': stops, 'stop_minutes': sum(s['minutes'] for s in stops),
            'unobserved_minutes': unobserved / 60}


def clear_stop_cache():
    with _stop_cache_lock:
        _stop_cache.clear()


def _window_stops(c, device, start, end, criteria):
    # Neighbours just outside the window keep the median honest at both edges.
    rows = c.execute('SELECT ts,power FROM samples WHERE device=? AND ts>=? AND ts<=? ORDER BY ts',
                     (device, start - MEDIAN_HALF_WINDOW, end + MEDIAN_HALF_WINDOW))
    return detect_stops([(r['ts'], r['power']) for r in rows], start, end, criteria)


def _cached_stops(c, device, start, end, criteria):
    """Same pattern as production._cached_interval_parts, for finished windows."""
    fingerprint = tuple(c.execute('SELECT COUNT(*),MIN(ts),MAX(ts) FROM samples WHERE device=? AND ts>=? AND ts<=?',
                                  (device, start - MEDIAN_HALF_WINDOW, end + MEDIAN_HALF_WINDOW)).fetchone())
    params = tuple(criteria[k] for k in RATING_DEFAULTS if k.startswith(('stop_', 'break_')))
    key = (device, start, end, params)
    with _stop_cache_lock:
        cached = _stop_cache.get(key)
    if cached and cached[0] == fingerprint:
        return cached[1]
    found = _window_stops(c, device, start, end, criteria)
    with _stop_cache_lock:
        _stop_cache.pop(key, None)
        while len(_stop_cache) >= STOP_CACHE_LIMIT:
            _stop_cache.pop(next(iter(_stop_cache)))  # Oldest stored entry first.
        _stop_cache[key] = (fingerprint, found)
    return found


def shift_stops(c, device, start, end, criteria, now):
    """Stops of one shift window up to `now`; None until the shift has started."""
    if start >= now:
        return None
    if end > now:
        return _window_stops(c, device, start, now, criteria)
    return _cached_stops(c, device, start, end, criteria)


def _rated_shift(c, device, row, config, now):
    found = shift_stops(c, device, row['start'], row['end'], rating_criteria(config), now)
    stop_minutes = found['stop_minutes'] if found else None
    fields = ('start', 'end', 'shift_number', 'kg', 'kwh', 'kwh_per_kg', 'finished', 'in_progress', 'status')
    return {**{k: row[k] for k in fields},
            'rating': shift_rating(row['kwh_per_kg'], row['kg'], stop_minutes, config),
            'stop_minutes': stop_minutes,
            'unobserved_minutes': found['unobserved_minutes'] if found else None,
            'stops': found['stops'] if found else []}


def _rated_history(c, device, day, config, now):
    """{day: [rated shifts]} for the RATING_DAYS days ending on `day`."""
    last = date.fromisoformat(day)
    history = {(last - timedelta(days=offset)).isoformat(): [] for offset in reversed(range(RATING_DAYS))}
    result = report(c, next(iter(history)), config, days=RATING_DAYS, now=now, include_legacy=False)
    for row in result['rows']:
        if row['day'] in history and not row.get('historical'):
            history[row['day']].append(_rated_shift(c, device, row, config, now))
    return history


def _minutes(value):
    return None if value is None else round(value, 1)


def _shift_view(shift):
    fields = ('start', 'end', 'shift_number', 'kg', 'kwh_per_kg', 'finished', 'in_progress', 'status', 'rating')
    return {**{k: shift[k] for k in fields},
            'stop_minutes': _minutes(shift['stop_minutes']),
            'unobserved_minutes': _minutes(shift['unobserved_minutes']),
            'stops': [{**stop, 'minutes': _minutes(stop['minutes'])} for stop in shift['stops']]}


def _history_view(history):
    fields = ('shift_number', 'start', 'kg', 'kwh_per_kg', 'rating')
    return [{'day': day, 'shifts': [{**{k: s[k] for k in fields}, 'stop_minutes': _minutes(s['stop_minutes'])}
                                    for s in rated]}
            for day, rated in history.items()]


def _day_chart(c, device, rated, criteria):
    """10-minute average kW, stamped mid-bucket, and the breaks across the day's shifts."""
    if not rated:
        return {'points': [], 'breaks': []}
    start, end = min(s['start'] for s in rated), max(s['end'] for s in rated)
    rows = c.execute('SELECT ?+CAST((ts-?)/? AS INTEGER)*? AS bucket, AVG(power)/1000 AS kw '
                     'FROM samples WHERE device=? AND ts>=? AND ts<? GROUP BY 1 ORDER BY 1',
                     (start, start, POINT_SECONDS, POINT_SECONDS, device, start, end))
    return {'points': [{'ts': r['bucket'] + POINT_SECONDS // 2, 'kw': r['kw']} for r in rows],
            'breaks': [{'start': a, 'end': b} for a, b in break_intervals(start, end, criteria)]}


def _criteria_view(criteria, targets):
    return {'target': targets['target'] if targets else None,
            'limit': targets['limit'] if targets else None,
            'min_kg': criteria['rating_min_kg'], 'max_stop_minutes': criteria['rating_max_stop_minutes'],
            'stop_power_kw': criteria['stop_power_kw'], 'stop_min_minutes': criteria['stop_min_minutes'],
            'breaks': [[criteria[f'break_{n}_start'], criteria[f'break_{n}_end']] for n in BREAK_NAMES]}


def ratings(c, day, config, now):
    """Payload of the ratings page for `day`; empty while no factory meter is set."""
    criteria, targets = rating_criteria(config), efficiency_targets(config)
    try:
        device = production.device_for_factory(c)
    except production.ProductionError:
        device = None
    history = _rated_history(c, device, day, config, now) if device else {}
    today = history.get(day, [])
    summary = day_summary(today, config)
    scores = [s['rating'] for rated in history.values() for s in rated]
    return {'day': day, 'ready': bool(device and targets), 'criteria': _criteria_view(criteria, targets),
            **summary, 'stop_minutes': _minutes(summary['stop_minutes']),
            'shifts': [_shift_view(s) for s in today], **_day_chart(c, device, today, criteria),
            'history': _history_view(history),
            'counts': {name: scores.count(name) for name in ('excellent', 'normal', 'poor')}}


# --- rekap per operator ----------------------------------------------------
# Satu shift dihitung sekali. Shift yang diisi beberapa operator menjadi grup
# sendiri, karena listrik satu shift tidak dapat dibagi ke tiap operator.

RECAP_MAX_DAYS = 92
UNKNOWN_OPERATOR = 'Belum tercatat'


def _shift_operators(c, starts):
    """{shift start: operator names} from active reports only."""
    if not starts:
        return {}
    window = (min(starts), max(starts))
    rows = c.execute('''SELECT start,operator_name FROM production_shift_entries
            WHERE status='active' AND start BETWEEN ? AND ?
        UNION SELECT start,operator_name FROM production_hours
            WHERE status='active' AND schedule_id IS NOT NULL AND start BETWEEN ? AND ?''', window * 2).fetchall()
    names = {start: set() for start in starts}
    for row in rows:
        names.get(row['start'], set()).add(row['operator_name'] or UNKNOWN_OPERATOR)
    return {start: tuple(sorted(found, key=str.casefold)) or (UNKNOWN_OPERATOR,) for start, found in names.items()}


def _mean(values):
    return sum(values) / len(values) if values else None


def _operator_summary(names, shifts):
    """kWh and the ratio use only shifts with complete energy, on both sides of the division."""
    measured = [s for s in shifts if s['complete']]
    measured_kg, kwh = sum(s['kg'] for s in measured), sum(s['kwh'] for s in measured)
    scores = [s['rating'] for s in shifts]
    return {'operators': list(names), 'shifts': len(shifts), 'entries': sum(s['entry_count'] for s in shifts),
            'kg': sum(s['kg'] for s in shifts), 'kg_per_shift': _mean([s['kg'] for s in shifts]),
            'measured_shifts': len(measured), 'kwh': kwh if measured else None,
            'kwh_per_kg': kwh / measured_kg if measured_kg else None,
            'stop_minutes_per_shift': _minutes(_mean([s['stop_minutes'] for s in shifts if s['stop_minutes'] is not None])),
            'counts': {name: scores.count(name) for name in ('excellent', 'normal', 'poor')}}


def operator_recap(c, start_day, end_day, config, now):
    """Finished, reported shifts grouped by who reported them; empty while no factory meter is set."""
    result = {'start_day': start_day, 'end_day': end_day, 'ready': False, 'unreported_shifts': 0, 'groups': []}
    try:
        device = production.device_for_factory(c)
    except production.ProductionError:
        return result
    days = (date.fromisoformat(end_day) - date.fromisoformat(start_day)).days + 1
    rows = [r for r in report(c, start_day, config, days=days, now=now, include_legacy=False)['rows']
            if r['kind'] == 'shift' and r['finished'] and not r.get('historical')]
    reported = [r for r in rows if r['kg'] is not None]
    operators = _shift_operators(c, [r['start'] for r in reported])
    groups = {}
    for row in reported:
        rated = {**_rated_shift(c, device, row, config, now), 'entry_count': row['entry_count'], 'complete': row['complete']}
        groups.setdefault(operators[row['start']], []).append(rated)
    ordered = sorted(groups.items(), key=lambda group: (len(group[0]), -len(group[1]), group[0]))
    return {**result, 'ready': True, 'unreported_shifts': sum(r['status'] == 'missing' for r in rows),
            'groups': [_operator_summary(names, shifts) for names, shifts in ordered]}
