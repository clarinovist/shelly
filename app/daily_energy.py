"""Calendar-day display summaries; no extrapolation of missing or partial days."""
from datetime import datetime, timedelta

from .energy import TZ


def annotate(rows, now):
    today = datetime.fromtimestamp(now, TZ).date().isoformat()
    result = []
    for raw in rows:
        row = dict(raw)
        complete = row['day'] < today and abs(row['seconds'] - 86400) < .01 and not row['resets']
        status = ('missing' if row['seconds'] <= 0 else 'ongoing' if row['day'] >= today
                  else 'complete' if complete else 'partial')
        result.append(row | {'day_status': status, 'average_eligible': complete})
    return result


def summarize(rows, now, days=30):
    today = datetime.fromtimestamp(now, TZ).date()
    first = (today - timedelta(days=days - 1)).isoformat()
    end = today.isoformat()
    selected = annotate([r for r in rows if first <= r['day'] <= end], now)
    recorded = [r for r in selected if r['seconds'] > 0]
    complete = [r for r in recorded if r['average_eligible']]
    current = next((r for r in recorded if r['day'] == end), None)

    def cost_total(values):
        return sum(r['cost'] for r in values) if values and all(r['cost'] is not None for r in values) else None

    average_cost = cost_total(complete)
    return {
        'start_day': first, 'end_day': end, 'calendar_days': days,
        'recorded_days': len(recorded), 'missing_days': days - len(recorded),
        'complete_days': len(complete), 'partial_days': sum(r['day_status'] == 'partial' for r in recorded),
        'estimated_complete_days': sum(bool(r['estimated_seconds'] or r.get('tariff_estimated_seconds')) for r in complete),
        'total_kwh': sum(r['kwh'] for r in recorded) if recorded else None,
        'total_cost': cost_total(recorded),
        'average_kwh': sum(r['kwh'] for r in complete) / len(complete) if complete else None,
        'average_cost': average_cost / len(complete) if average_cost is not None else None,
        'today_kwh': current['kwh'] if current else None,
        'today_cost': current['cost'] if current else None,
        'today_seconds': current['seconds'] if current else 0,
    }
