"""Calendar-month recaps built strictly from recorded daily rows.

Same honesty rules as the daily summary: months describe what was actually
recorded — gaps stay visible and are never extrapolated or silently folded
into neighbouring months. Costs reuse the tariff currently configured through
billing.price_days (price history is not reconstructed) and unpriced days stay
explicit, exactly like the month-to-date dashboard totals in billing.cost_totals.
"""
import calendar
from datetime import datetime

from . import billing, daily_energy
from .energy import TZ

TOU_KEYS = ('lwbp_kwh', 'wbp_kwh', 'lwbp_cost', 'wbp_cost')


def _month_bounds(year, month):
    """WIB timestamps delimiting a calendar month; Asia/Jakarta has no DST."""
    start = datetime(year, month, 1, tzinfo=TZ)
    if month == 12:
        end = datetime(year + 1, 1, 1, tzinfo=TZ)
    else:
        end = datetime(year, month + 1, 1, tzinfo=TZ)
    return start.timestamp(), end.timestamp()


def recap(c, device, rows, now, config):
    """One aggregate row per calendar month from the first record until today.

    Rows carry raw recorded values; the UI and CSV layers decide presentation
    and rounding, mirroring how daily_energy stays presentation-free.
    """
    grouped = {}
    for row in rows:
        grouped.setdefault(row['day'][:7], []).append(row)
    if not grouped:
        return []
    local = datetime.fromtimestamp(now, TZ)
    this_month = local.strftime('%Y-%m')
    first = min(grouped)
    if first > this_month:  # Defensive: a clock jump backwards must not spin forever.
        return []
    ready = billing.configured(config)
    tou = config.get('tariff_mode', 'flat') == 'tou'

    months = []
    year, month = int(first[:4]), int(first[5:7])
    while True:
        tag = f'{year:04d}-{month:02d}'
        if tag > this_month:
            break
        start_ts, end_ts = _month_bounds(year, month)
        day_count = calendar.monthrange(year, month)[1]
        elapsed_days = local.day if tag == this_month else day_count
        elapsed_seconds = max(1, now - start_ts) if tag == this_month else end_ts - start_ts
        rows_month = grouped.get(tag, [])
        priced = billing.price_days(c, device, rows_month, config) if rows_month else []
        # The daily row is the single source of truth; seconds<=0 rows never
        # price as consumption and match the dashboard's missing-day handling.
        recorded = [row for row in daily_energy.annotate(priced, now) if row['seconds'] > 0]
        prised = [r for r in recorded if r['cost'] is not None] if ready else []
        seconds = sum(r['seconds'] for r in recorded)
        entry = {
            'month': tag, 'ongoing': tag == this_month,
            'day_count': day_count, 'elapsed_days': elapsed_days,
            'recorded_days': len(recorded),
            'missing_days': max(0, elapsed_days - len(recorded)),
            'complete_days': sum(r['day_status'] == 'complete' for r in recorded),
            'partial_days': sum(r['day_status'] == 'partial' for r in recorded),
            'kwh': sum(r['kwh'] for r in recorded), 'seconds': seconds,
            'estimated_seconds': sum(r['estimated_seconds'] for r in recorded),
            'resets': sum(r['resets'] for r in recorded),
            'coverage': min(100, seconds / elapsed_seconds * 100),
        }
        # Cost fields keep the cost_totals contract: the priced subtotal is
        # shown only alongside an explicit unpriced day count, never passed
        # off as a complete month when any recorded day has no price.
        entry['cost'] = (sum(r['cost'] for r in prised)
                         if ready and (prised or not rows_month) else None)
        entry['priced_days'] = len(prised) if ready else None
        entry['unpriced_days'] = (len(recorded) - len(prised)) if ready else None
        if tou and ready:
            for key in TOU_KEYS:
                entry[key] = sum(r[key] or 0 for r in recorded)
        else:
            for key in TOU_KEYS:
                entry[key] = None
        for key in ('tariff_unknown_kwh', 'tariff_unknown_seconds', 'tariff_estimated_seconds'):
            entry[key] = sum(r[key] for r in recorded)
        months.append(entry)
        if tag == this_month:
            break
        month += 1
        if month == 13:
            month, year = 1, year + 1
    return months
