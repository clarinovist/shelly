"""Normalize only meter telemetry; never persist cloud credentials/network metadata."""
import calendar
import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Asia/Jakarta')


def number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def normalize(device_id, status, now):
    meter, energy = status.get('em:0', {}), status.get('emdata:0', {})
    power, total = number(meter.get('total_act_power')), number(energy.get('total_act'))
    if power is None or total is None or total < 0:
        return None
    try:
        ts = datetime.fromisoformat(status['_updated'].replace('Z', '+00:00'))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        ts = ts.timestamp()
    except (ValueError, KeyError, TypeError):
        return None  # Do not turn missing source timestamps into fresh measurements.
    if ts > now + 120:
        return None
    info = status.get('_dev_info', {})
    return {
        'id': device_id, 'model': info.get('code', 'Shelly 3-phase meter'),
        'online': info.get('online', status.get('cloud', {}).get('connected', False)) is True,
        'ts': ts, 'power': power, 'energy_wh': total,
        'export_wh': number(energy.get('total_act_ret')),
        'temperature': number(status.get('temperature:0', {}).get('tC')),
        'phases': [{
            'phase': p.upper(), 'power': number(meter.get(f'{p}_act_power')),
            'voltage': number(meter.get(f'{p}_voltage')), 'current': number(meter.get(f'{p}_current')),
            'pf': number(meter.get(f'{p}_pf')), 'frequency': number(meter.get(f'{p}_freq')),
        } for p in 'abc'],
    }


def split_interval(start, end, kwh):
    """Allocate a cumulative counter delta across local calendar days.

    Within-day counter deltas are measured. Allocation across midnight is an
    estimate; gaps > 5 minutes are flagged even when energy totals remain valid.
    """
    if end <= start:
        return []
    duration = end - start
    crosses_day = datetime.fromtimestamp(start, TZ).date() != datetime.fromtimestamp(end - .001, TZ).date()
    result = []
    cursor = start
    while cursor < end:
        local = datetime.fromtimestamp(cursor, TZ)
        midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), TZ).timestamp()
        boundary = min(midnight, end)
        seconds = boundary - cursor
        result.append((local.date().isoformat(), kwh * seconds / duration, seconds,
                       seconds if duration > 300 or crosses_day else 0))
        cursor = boundary
    return result


def period_totals(rows, now, first_ts):
    local = datetime.fromtimestamp(now, TZ)
    today, month = local.date().isoformat(), local.strftime('%Y-%m')
    daily = next((r for r in rows if r['day'] == today), {})
    monthly = [r for r in rows if r['day'].startswith(month)]
    seconds = sum(r['seconds'] for r in monthly)
    elapsed = now - local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
    kwh = sum(r['kwh'] for r in monthly)
    # A short commissioning window is not a defensible monthly forecast.
    forecast = None
    if first_ts is not None and now - first_ts >= 7 * 86400 and seconds >= elapsed * .9:
        forecast = kwh / seconds * calendar.monthrange(local.year, local.month)[1] * 86400
    return {
        'today_kwh': daily.get('kwh', 0), 'today_seconds': daily.get('seconds', 0),
        'month_kwh': kwh, 'month_seconds': seconds,
        'month_coverage': min(100, seconds / max(1, elapsed) * 100),
        'month_estimated_seconds': sum(r['estimated_seconds'] for r in monthly),
        'month_resets': sum(r['resets'] for r in monthly),
        'forecast_kwh': forecast,
    }
