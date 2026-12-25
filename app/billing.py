"""Energy-only estimates under the CURRENT tariff configuration, not PLN invoices.

Ledger intervals preserve counter deltas independently of tariff settings. Only
intervals crossing a boundary need proportional allocation. Missing time detail
is explicitly unpriced, never fabricated from a daily average.
"""
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from threading import Lock

from .energy import TZ

# Compact results only (a few hundred bytes per day), so more than two years of
# one meter fit; raw ledgers are never retained.
DAY_CACHE_LIMIT = 800
_day_cache = {}
_day_cache_lock = Lock()

WIB_OFFSET = 7 * 3600  # Asia/Jakarta does not observe DST.
DAY_SECONDS = 86400
BOUNDARY_MARGIN = .001

TARIFF_FIELDS = ('tariff_mode', 'tariff', 'tariff_lwbp', 'tariff_wbp', 'wbp_start', 'wbp_end')


def tariff_info(config, now=None):
    info = {key: config.get(key) for key in TARIFF_FIELDS}
    info['tariff_mode'] = config.get('tariff_mode', 'flat')
    info['timezone'] = 'Asia/Jakarta'
    info['configured'] = configured(config)
    info['active_band'] = None
    if now is not None and info['configured']:
        info['active_band'] = band_at(now, config) if info['tariff_mode'] == 'tou' else 'flat'
    return info


def configured(config):
    if config.get('tariff_mode', 'flat') == 'flat':
        return config.get('tariff') is not None
    return (config.get('tariff_lwbp') is not None and config.get('tariff_wbp') is not None
            and bool(config.get('wbp_start')) and bool(config.get('wbp_end'))
            and config['wbp_start'] != config['wbp_end'])


@lru_cache(maxsize=256)
def clock_minutes(value):
    hour, minute = map(int, value.split(':'))
    return hour * 60 + minute


def band_at(ts, config):
    local = datetime.fromtimestamp(ts, TZ)
    minute = local.hour * 60 + local.minute
    start, end = clock_minutes(config['wbp_start']), clock_minutes(config['wbp_end'])
    peak = start <= minute < end if start < end else minute >= start or minute < end
    return 'wbp' if peak else 'lwbp'


@lru_cache(maxsize=1024)
def _wib_day(index):
    return (date(1970, 1, 1) + timedelta(days=index)).isoformat()


def _single_allocation(start, end, kwh, config):
    """The usual ~30 s interval lies inside one day and band; None when it may not.

    Anything touching a boundary is left to the exact split below, so this only
    skips calendar math whose outcome is already certain.
    """
    index, second = divmod(start + WIB_OFFSET, DAY_SECONDS)
    low, high = second - BOUNDARY_MARGIN, second + (end - start) + BOUNDARY_MARGIN
    peak_start, peak_end = clock_minutes(config['wbp_start']) * 60, clock_minutes(config['wbp_end']) * 60
    if low <= 0 or high >= DAY_SECONDS or low <= peak_start <= high or low <= peak_end <= high:
        return None
    peak = (peak_start <= second < peak_end if peak_start < peak_end
            else second >= peak_start or second < peak_end)
    seconds = end - start
    return {'day': _wib_day(int(index)), 'band': 'wbp' if peak else 'lwbp',
            'kwh': kwh * seconds / seconds, 'seconds': seconds,
            'estimated_seconds': seconds if seconds > 300 else 0}


def allocations(start, end, kwh, config):
    if end <= start:
        return []
    single = _single_allocation(start, end, kwh, config)
    return [single] if single else _split_allocations(start, end, kwh, config)


def _split_allocations(start, end, kwh, config):
    cursor = start
    parts = []
    while cursor < end:
        local = datetime.fromtimestamp(cursor, TZ)
        midnight = datetime.combine(local.date() + timedelta(days=1), time(), TZ).timestamp()
        boundaries = [end, midnight]
        for key in ('wbp_start', 'wbp_end'):
            boundary = datetime.combine(local.date(), time.fromisoformat(config[key]), TZ).timestamp()
            if boundary > cursor:
                boundaries.append(boundary)
        stop = min(boundaries)
        parts.append({'day': local.date().isoformat(), 'band': band_at(cursor, config),
                      'kwh': kwh * (stop - cursor) / (end - start), 'seconds': stop - cursor})
        cursor = stop
    crosses_midnight = datetime.fromtimestamp(start, TZ).date() != datetime.fromtimestamp(end - .001, TZ).date()
    # Tariff boundaries split exact proportional energy; only a long polling gap
    # or a midnight split makes the allocation an estimate.
    estimated = end - start > 300 or crosses_midnight
    for part in parts:
        part['estimated_seconds'] = part['seconds'] if estimated else 0
    return parts


def _day_parts(day, intervals, wbp_start, wbp_end):
    """Split one day's ledger into tariff bands; pure and comparatively slow."""
    result = [0.0, 0.0, 0.0, 0.0]  # lwbp, wbp, seconds, allocation-estimated seconds
    schedule = {'wbp_start': wbp_start, 'wbp_end': wbp_end}
    for start, end, kwh in intervals:
        for part in allocations(start, end, kwh, schedule):
            if part['day'] == day:
                result[1 if part['band'] == 'wbp' else 0] += part['kwh']
                result[2] += part['seconds']
                result[3] += part['estimated_seconds']
    return tuple(result)


def clear_day_cache():
    with _day_cache_lock:
        _day_cache.clear()


def _cached_day_parts(c, device, day, wbp_start, wbp_end):
    """Reuse a day's split until its ledger changes.

    SQLite fingerprints the day so unchanged days skip both loading thousands of
    intervals and the date math. One entry per day and schedule: today's newer
    result replaces the older one instead of accumulating beside it.
    """
    start = datetime.combine(datetime.fromisoformat(day).date(), time(), TZ).timestamp()
    end = start + 86400  # Asia/Jakarta does not observe DST.
    # Ledger key (device,end) lets SQLite seek directly into the requested day.
    # The first interval ending beyond midnight may straddle the day boundary.
    tail = c.execute('''SELECT start,end,kwh FROM energy_intervals
        WHERE device=? AND end>? ORDER BY end LIMIT 1''', (device, end)).fetchone()
    tail = tuple(tail) if tail and tail['start'] < end else None
    # The weighted sum also notices energy moved between hours of the same day.
    summary = c.execute('''SELECT COUNT(*),MIN(start),MAX(end),SUM(kwh),SUM(end-start),SUM(kwh*(end-?))
        FROM energy_intervals WHERE device=? AND end>? AND end<=?''', (start, device, start, end)).fetchone()
    fingerprint = (*summary, tail)
    key = (device, day, wbp_start, wbp_end)
    with _day_cache_lock:
        cached = _day_cache.get(key)
    if cached and cached[0] == fingerprint:
        return cached[1]
    ledger = [tuple(r) for r in c.execute('''SELECT start,end,kwh FROM energy_intervals
        WHERE device=? AND end>? AND end<=? ORDER BY end''', (device, start, end))]
    parts = _day_parts(day, ledger + ([tail] if tail else []), wbp_start, wbp_end)
    with _day_cache_lock:
        _day_cache.pop(key, None)
        while len(_day_cache) >= DAY_CACHE_LIMIT:
            _day_cache.pop(next(iter(_day_cache)))  # Oldest stored entry first.
        _day_cache[key] = (fingerprint, parts)
    return parts


def price_days(c, device, rows, config):
    priced = []
    ready = configured(config)
    tou = config.get('tariff_mode', 'flat') == 'tou'
    for raw in rows:
        row = dict(raw)
        row.update(cost=None, lwbp_kwh=None, wbp_kwh=None, lwbp_cost=None, wbp_cost=None,
                   tariff_unknown_kwh=0.0, tariff_unknown_seconds=0.0,
                   tariff_estimated_seconds=0.0, tariff_complete=not tou)
        if not tou:
            row['cost'] = row['kwh'] * config['tariff'] if ready else None
        elif ready:
            lwbp, wbp, seconds, estimated = _cached_day_parts(c, device, row['day'], config['wbp_start'], config['wbp_end'])
            row.update(lwbp_kwh=lwbp, wbp_kwh=wbp,
                       lwbp_cost=lwbp * config['tariff_lwbp'], wbp_cost=wbp * config['tariff_wbp'],
                       tariff_unknown_kwh=max(0, row['kwh'] - lwbp - wbp),
                       tariff_unknown_seconds=max(0, row['seconds'] - seconds),
                       tariff_estimated_seconds=estimated)
            # A tiny float tolerance is not a license to silently price missing history.
            complete = abs(row['kwh'] - lwbp - wbp) < 1e-6 and abs(row['seconds'] - seconds) < .01
            row['tariff_complete'] = complete
            if complete:
                row['cost'] = row['lwbp_cost'] + row['wbp_cost']
        priced.append(row)
    return priced


def cost_totals(rows, totals, now, config):
    today = datetime.fromtimestamp(now, TZ).date().isoformat()
    current = [r for r in rows if r['day'] == today]
    ready = configured(config)
    month_priced = [r for r in rows if r['cost'] is not None]
    unpriced_month = len(rows) - len(month_priced)
    for prefix, selected in [('today', current), ('month', rows)]:
        priced = [r for r in selected if r['cost'] is not None]
        # Partial months expose the priced subtotal plus the unpriced day count;
        # callers must not present that subtotal as a complete month.
        totals[f'{prefix}_cost'] = (sum(r['cost'] for r in priced)
                                    if ready and (priced or not selected) else None)
        totals[f'{prefix}_priced_days'] = len(priced) if ready else None
        totals[f'{prefix}_unpriced_days'] = len(selected) - len(priced) if ready else None
        for key in ('lwbp_kwh', 'wbp_kwh', 'lwbp_cost', 'wbp_cost'):
            totals[f'{prefix}_{key}'] = sum(r[key] or 0 for r in selected) if config.get('tariff_mode') == 'tou' and ready else None
        for key in ('tariff_unknown_kwh', 'tariff_unknown_seconds', 'tariff_estimated_seconds'):
            totals[f'{prefix}_{key}'] = sum(r[key] for r in selected)
    totals['forecast_cost'] = None
    if totals['forecast_kwh'] is not None and totals['month_cost'] is not None:
        # A partial month must extrapolate from priced energy only, not dilute
        # the blended rate with kWh that has no price yet.
        priced_kwh = sum(r.get('kwh', 0) for r in month_priced)
        denominator = priced_kwh if unpriced_month else totals['month_kwh']
        if denominator > 0:
            # Extrapolate observed blended rate, not the rate active at request time.
            totals['forecast_cost'] = totals['forecast_kwh'] * totals['month_cost'] / denominator
        else:
            totals['forecast_cost'] = 0.0
    return totals


def account_month_cost_detail(c, month, config):
    """Return (priced cost, unpriced day count) across every meter this month."""
    if not configured(config):
        return None, None
    if config.get('tariff_mode', 'flat') == 'flat':
        kwh = c.execute('SELECT COALESCE(SUM(kwh),0) FROM daily WHERE day LIKE ?', (month + '%',)).fetchone()[0]
        return kwh * config['tariff'], 0
    total, priced, unpriced = 0.0, 0, 0
    for device in c.execute('SELECT DISTINCT device FROM daily WHERE day LIKE ?', (month + '%',)).fetchall():
        rows = c.execute('SELECT * FROM daily WHERE device=? AND day LIKE ? ORDER BY day', (device['device'], month + '%')).fetchall()
        for row in price_days(c, device['device'], rows, config):
            if row['cost'] is None:
                unpriced += 1
            else:
                priced += 1
                total += row['cost']
    return (total if priced else None), unpriced


def account_month_cost(c, month, config):
    return account_month_cost_detail(c, month, config)[0]
