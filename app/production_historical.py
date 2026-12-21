"""Read-only shift recap of legacy hourly inputs, never a schedule or data migration."""
from datetime import datetime

from . import production, production_entries, production_items
from .energy import TZ

DURATION = 12 * 3600
START_MINUTE = 7 * 60
NOTICE = ('Rekap historis: input lama dijumlahkan menurut periode produksi dalam shift 07.00–19.00 / '
          '19.00–07.00 WIB, bukan waktu kirim. Shift malam mengikuti tanggal mulai. '
          'Data asli tetap di Riwayat; listrik dihitung sekali untuk seluruh shift.')


def report_rows(c, base, days, config, now):
    first = c.execute('SELECT * FROM production_shift_schedules ORDER BY effective_start LIMIT 1').fetchone()
    # Only the explicitly approved historical pattern; no clock/pattern guesses.
    if not first or first['shift_count'] != 2 or first['start_minute'] != START_MINUTE:
        return [], 0
    stop = base + days * 86400
    if base >= first['effective_start']:
        return [], 0
    # Include the following morning for night shifts assigned to their start date.
    records = c.execute('''SELECT * FROM production_hours WHERE schedule_id IS NULL
        AND start>=? AND start<? ORDER BY start''',
        (base, min(stop + START_MINUTE * 60, first['effective_start']))).fetchall()
    groups, unmapped = {}, 0
    for record in records:
        local = datetime.fromtimestamp(record['start'], TZ)
        anchor = int(local.replace(hour=7, minute=0, second=0, microsecond=0).timestamp())
        start = anchor + ((record['start'] - anchor) // DURATION) * DURATION
        if not base <= start < stop:
            continue
        end = start + DURATION
        if not record['start'] < record['period_end'] <= end or end > first['effective_start']:
            unmapped += 1
            continue  # Never split kg across boundaries or overlap the active schedule.
        groups.setdefault(start, []).append({**dict(record), 'items': production_items.record_lines(c, record['start'])})
    rows = []
    for start, records in groups.items():
        end = start + DURATION
        local = datetime.fromtimestamp(start, TZ)
        finished = end <= now
        active = [r for r in records if r['status'] == 'active']
        devices = {r['device'] for r in (active or records)}
        device = next(iter(devices)) if len(devices) == 1 else None
        if device is None:
            energy = {'kwh': None, 'cost': None, 'complete': False, 'covered_seconds': 0,
                      'estimated_seconds': 0, 'lwbp_kwh': None, 'wbp_kwh': None}
        else:
            energy = production.interval_energy(c, device, start, end, config)
        aggregate = production_entries.aggregate(records)
        rows.append({'start': start, 'end': end, 'day': local.date().isoformat(), 'hour': local.hour,
                     'shift_number': 1 if local.hour == 7 else 2, 'shift_count': 2,
                     'schedule_id': None, 'kind': 'shift', 'historical': True, 'can_input': False,
                     'finished': finished, 'device': device, 'energy_issue': 'mixed_meters' if device is None else None,
                     'source_records': [f'legacy:{r["start"]}' for r in records], 'legacy_version': 0,
                     **aggregate, **energy,
                     **production.metrics(aggregate['kg'], energy['kwh'], energy['cost'], energy['complete'] and finished)})
    return rows, unmapped
