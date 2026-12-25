"""Versioned factory shifts in WIB. No default schedule or fabricated hourly kg."""
import calendar
import re
import time
from datetime import date, datetime, timedelta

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


def history_month_summary(c, device, month, kg_row, now, config):
    """Month kg and shift counts, with ratios from the reported shifts only."""
    expected = _finished_shifts(c, month, now)
    reported = _reported_shifts(c, month)
    reported_starts = {s['start'] for s in reported}
    ratio = _month_ratio(c, device, reported, now, config)
    return {
        'kg': kg_row['grams'] / 1000 if kg_row else None,
        'expected_shifts': len(expected),
        'reported_shifts': len(expected & reported_starts),
        'missing_shifts': len(expected - reported_starts),
        **ratio,
        'rating': efficiency_rating(ratio['kwh_per_kg'], config),
    }


def history_months(c, device, months, now, config):
    """New month rows with a 'production' block; never mutates the input rows."""
    if not history_factory_meter(c, device):
        return [m | {'production': None} for m in months]
    kg = _month_kg(c)
    return [m | {'production': history_month_summary(c, device, m['month'], kg.get(m['month']), now, config)} for m in months]
