"""Finished pellet output matched to whole-factory energy in completed WIB hours."""
import json
import re
import time
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from threading import Lock

from . import billing
from .energy import TZ


class ProductionError(ValueError):
    pass


def hour_start(day, hour, now=None):
    now = time.time() if now is None else now
    try:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day) or isinstance(hour, bool) or int(hour) != float(hour) or not 0 <= int(hour) <= 23:
            raise ValueError()
        start = int(datetime.combine(date.fromisoformat(day), datetime.min.time(), TZ).timestamp()) + int(hour) * 3600
    except (ValueError, TypeError, OverflowError):
        raise ProductionError('Tanggal/jam tidak valid. Gunakan YYYY-MM-DD dan jam 00–23 WIB.')
    if start + 3600 > now:
        raise ProductionError('Hanya periode satu jam yang sudah selesai yang boleh dilaporkan.')
    if start < now - 366 * 86400:
        raise ProductionError('Input dibatasi sampai 365 hari ke belakang.')
    return start


def parse_kg(value):
    # Decimal comma OR point; thousands separators are intentionally not accepted.
    text = str(value).strip()
    if not re.fullmatch(r'\d{1,7}(?:[.,]\d{1,3})?', text):
        raise ProductionError('Masukkan kg tanpa pemisah ribuan, misalnya 1000 atau 1000,5 (maks. 3 desimal).')
    try:
        kg = Decimal(text.replace(',', '.'))
        if not 0 <= kg <= 1_000_000:
            raise InvalidOperation()
        return int(kg * 1000)
    except InvalidOperation:
        raise ProductionError('Berat harus 0–1.000.000 kg.')


def device_for_factory(c):
    config = c.execute('SELECT * FROM production_config WHERE id=1').fetchone()
    if config['device']:
        if not c.execute('SELECT 1 FROM devices WHERE id=?', (config['device'],)).fetchone():
            raise ProductionError('Meter pabrik yang dikonfigurasi tidak ditemukan.')
        return config['device']
    devices = c.execute('SELECT id FROM devices ORDER BY id LIMIT 2').fetchall()
    if len(devices) != 1:
        raise ProductionError('Admin perlu memilih satu meter utama seluruh pabrik di menu Produksi.')
    return devices[0]['id']


def save_record(c, start, grams, actor, source, reason='', expected_version=0, now=None, *, operator_id=None, items=None):
    """Caller holds BEGIN IMMEDIATE; insert/update and audit commit together."""
    now = time.time() if now is None else now
    local = datetime.fromtimestamp(start, TZ)
    if start != hour_start(local.date().isoformat(), local.hour, now):
        raise ProductionError('Periode harus dimulai tepat pada jam penuh WIB.')
    existing = c.execute('SELECT schedule_id FROM production_hours WHERE start=?', (start,)).fetchone()
    if existing and existing['schedule_id'] is not None:
        raise ProductionError('Gunakan formulir shift untuk mengoreksi laporan shift.')
    active = c.execute('SELECT 1 FROM production_shift_schedules WHERE effective_start<? LIMIT 1', (start + 3600,)).fetchone()
    if not existing and active:
        raise ProductionError('Periode ini memakai jadwal shift. Gunakan input per shift.')
    return _save_period(c, start, start + 3600, grams, actor, source, reason, expected_version, now,
                        operator_id=operator_id, items=items)


def _save_period(c, start, end, grams, actor, source, reason, expected_version, now, *,
                 operator_id=None, schedule_id=None, shift_number=None, operational_day=None, items=None):
    """Internal writer. Public hourly/shift entry points validate authoritative periods."""
    if not isinstance(grams, int) or isinstance(grams, bool) or not 0 <= grams <= 1_000_000_000:
        raise ProductionError('Berat tidak valid.')
    from . import production_items
    row = c.execute('SELECT * FROM production_hours WHERE start=?', (start,)).fetchone()
    if row and row['status'] == 'cancelled':
        raise ProductionError('Laporan sudah dibatalkan. Riwayat dipertahankan dan tidak dapat ditimpa.')
    if type(expected_version) is not int or (row['version'] if row else 0) != expected_version:
        raise ProductionError('Laporan periode ini sudah ada atau berubah. Muat ulang sebelum mengoreksi; data tidak ditimpa.')
    if c.execute('SELECT 1 FROM production_shift_entries WHERE start<? AND period_end>? LIMIT 1', (end,start)).fetchone() and not row:
        raise ProductionError('Shift sudah memiliki input tambahan. Gunakan Tambah input, bukan laporan tunggal.')
    if row and (row['period_end'] != end or row['schedule_id'] != schedule_id):
        raise ProductionError('Identitas periode tidak boleh berubah saat koreksi.')
    if c.execute('SELECT 1 FROM production_hours WHERE start<>? AND start<? AND period_end>? LIMIT 1',
                 (start, end, start)).fetchone():
        raise ProductionError('Periode bertumpang tindih dengan laporan yang sudah ada.')
    if row and len(reason.strip()) < 5:
        raise ProductionError('Koreksi wajib disertai alasan minimal 5 karakter.')
    if operator_id is not None and (isinstance(operator_id, bool) or not isinstance(operator_id, int) or not 1 <= operator_id <= 2**63-1):
        raise ProductionError('Pilih operator produksi yang valid.')
    if row and (operator_id is None or operator_id == row['operator_id']):
        # Correcting kg must not silently rename old reports or require a retired
        # worker to be reactivated. Legacy reports may still have no worker.
        operator_id, operator_name = row['operator_id'], row['operator_name']
    else:
        worker = c.execute('SELECT * FROM production_workers WHERE id=? AND active=1 AND deleted_at IS NULL', (operator_id,)).fetchone()
        if not worker:
            raise ProductionError('Pilih operator produksi aktif. Admin mengelola daftar operator di website.')
        operator_name = worker['name']
    previous_items = production_items.record_lines(c, start) if row else []
    if items is None:
        normalized = previous_items
        if normalized and grams != sum(item['grams'] for item in normalized):
            raise ProductionError('Koreksi berat laporan multi-item melalui rincian item, bukan total saja.')
        if not row and production_items.catalog_required(c):
            raise ProductionError('Pilih rincian item untuk laporan baru; daftar item sudah digunakan.')
    else:
        normalized = production_items.validate_lines(c, items, existing=previous_items)
        if sum(item['grams'] for item in normalized) != grams:
            raise ProductionError('Total kg tidak cocok dengan jumlah rincian item.')
    device = row['device'] if row else device_for_factory(c)
    reported_by = row['reported_by'] if row else actor
    version = expected_version + 1
    c.execute('''INSERT INTO production_hours(start,device,grams,version,actor,source,updated,operator_id,operator_name,reported_by,
                 period_end,schedule_id,shift_number,operational_day)
                 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(start) DO UPDATE SET
                 grams=excluded.grams,version=excluded.version,actor=excluded.actor,source=excluded.source,updated=excluded.updated,
                 operator_id=excluded.operator_id,operator_name=excluded.operator_name''',
              (start, device, grams, version, actor, source, now, operator_id, operator_name, reported_by,
               end, schedule_id, shift_number, operational_day))
    c.execute('''INSERT INTO production_audit(start,version,before_grams,after_grams,actor,source,reason,created,
                 before_operator_id,before_operator_name,after_operator_id,after_operator_name) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
              (start, version, row['grams'] if row else None, grams, actor, source, reason.strip(), now,
               row['operator_id'] if row else None, row['operator_name'] if row else None, operator_id, operator_name))
    production_items.write_lines(c, start, normalized)
    c.execute('UPDATE production_audit SET before_items=?,after_items=?,before_status=?,after_status=? WHERE start=? AND version=?',
              (json.dumps(previous_items), json.dumps(normalized), row['status'] if row else None, 'active', start, version))
    return dict(c.execute('SELECT * FROM production_hours WHERE start=?', (start,)).fetchone())


INTERVAL_CACHE_LIMIT = 2000
_interval_cache = {}
_interval_cache_lock = Lock()


def clear_interval_cache():
    with _interval_cache_lock:
        _interval_cache.clear()


def _interval_parts(ledger, start, end, split_config):
    """Energy, coverage and LWBP/WBP split of one window; the expensive part."""
    total = seconds = estimated = 0.0
    bands = {'lwbp': 0.0, 'wbp': 0.0}
    for row_start, row_end, row_kwh in ledger:
        a, b = max(start, row_start), min(end, row_end)
        if b <= a:
            continue
        kwh = row_kwh * (b - a) / (row_end - row_start)
        total += kwh
        seconds += b - a
        allocated = row_end - row_start > 300 or a != row_start or b != row_end
        if split_config:
            parts = billing.allocations(a, b, kwh, split_config)
            for part in parts:
                bands[part['band']] += part['kwh']
            allocated = allocated or any(p['estimated_seconds'] > 0 for p in parts)
        if allocated:
            estimated += b - a
    return total, seconds, estimated, bands['lwbp'], bands['wbp']


def _cached_interval_parts(c, device, start, end, split_config):
    """Reuse a window's split until its ledger changes, like billing's day cache.

    A finished shift's intervals no longer change, so each refresh only pays for
    one aggregate query; a running shift's fingerprint moves with new samples.
    Tariff prices are not part of the key: cost is recomputed from the bands.
    """
    tail = c.execute('SELECT start,end,kwh FROM energy_intervals WHERE device=? AND end>? ORDER BY end LIMIT 1',
                     (device, end)).fetchone()
    tail = tuple(tail) if tail and tail['start'] < end else None
    summary = tuple(c.execute('''SELECT COUNT(*),MIN(start),MAX(end),SUM(kwh),SUM(end-start),SUM(kwh*(end-?))
        FROM energy_intervals WHERE device=? AND end>? AND end<=?''', (start, device, start, end)).fetchone())
    fingerprint = (*summary, tail)
    schedule = (split_config['wbp_start'], split_config['wbp_end']) if split_config else None
    key = (device, start, end, schedule)
    with _interval_cache_lock:
        cached = _interval_cache.get(key)
    if cached and cached[0] == fingerprint:
        return cached[1]
    ledger = [tuple(r) for r in c.execute('SELECT start,end,kwh FROM energy_intervals WHERE device=? AND end>? AND end<=? ORDER BY end',
                                          (device, start, end))]
    parts = _interval_parts(ledger + ([tail] if tail else []), start, end, split_config)
    with _interval_cache_lock:
        _interval_cache.pop(key, None)
        while len(_interval_cache) >= INTERVAL_CACHE_LIMIT:
            _interval_cache.pop(next(iter(_interval_cache)))  # Oldest stored entry first.
        _interval_cache[key] = (fingerprint, parts)
    return parts


def interval_energy(c, device, start, end, config):
    tou = config.get('tariff_mode') == 'tou'
    ready = billing.configured(config)
    total, seconds, estimated, lwbp, wbp = _cached_interval_parts(c, device, start, end, config if tou and ready else None)
    bands = {'lwbp': lwbp, 'wbp': wbp}
    complete = abs(seconds - (end - start)) < .01
    cost = None
    if complete and ready:
        cost = bands['lwbp'] * config['tariff_lwbp'] + bands['wbp'] * config['tariff_wbp'] if tou else total * config['tariff']
    return {'kwh': total, 'covered_seconds': seconds, 'complete': complete, 'estimated_seconds': estimated,
            'cost': cost, 'lwbp_kwh': bands['lwbp'] if tou and ready else None,
            'wbp_kwh': bands['wbp'] if tou and ready else None}


def metrics(kg, kwh, cost, complete):
    return {'rp_per_kg': cost / kg if complete and kg and cost is not None else None,
            'kwh_per_kg': kwh / kg if complete and kg else None,
            'kg_per_kwh': kg / kwh if complete and kg is not None and kwh > 0 else None}


def report(c, day, config, hours=24, now=None):
    now = time.time() if now is None else now
    start = int(datetime.combine(date.fromisoformat(day), datetime.min.time(), TZ).timestamp())
    current_device = None
    try:
        current_device = device_for_factory(c)
    except ProductionError:
        pass
    from . import production_items
    rows = []
    for index in range(hours):
        stamp = start + index * 3600
        if stamp >= now:
            break
        record = c.execute('SELECT * FROM production_hours WHERE start=? AND schedule_id IS NULL', (stamp,)).fetchone()
        device = record['device'] if record else current_device
        energy = interval_energy(c, device, stamp, stamp + 3600, config) if device else {
            'kwh': 0, 'covered_seconds': 0, 'complete': False, 'estimated_seconds': 0, 'cost': None,
            'lwbp_kwh': None, 'wbp_kwh': None}
        finished = stamp + 3600 <= now
        cancelled = bool(record and record['status'] == 'cancelled')
        kg = record['grams'] / 1000 if record and not cancelled else None
        scheduled = bool(c.execute('SELECT 1 FROM production_shift_schedules WHERE effective_start<? LIMIT 1', (stamp + 3600,)).fetchone())
        rows.append({'start': stamp, 'end': stamp + 3600, 'day': datetime.fromtimestamp(stamp,TZ).date().isoformat(),
                     'kind': 'hourly', 'can_input': not cancelled and (bool(record) or not scheduled),
                     'status': record['status'] if record else 'missing',
                     'items': production_items.record_lines(c, stamp) if record else [],
                     'hour': index, 'finished': finished, 'kg': kg,
                     'version': record['version'] if record else 0, 'actor': record['actor'] if record else None,
                     'source': record['source'] if record else None, 'updated': record['updated'] if record else None,
                     'operator_id': record['operator_id'] if record else None,
                     'operator_name': record['operator_name'] if record else None,
                     'reported_by': record['reported_by'] if record else None,
                     'device': device, **energy, **metrics(kg, energy['kwh'], energy['cost'], energy['complete'] and finished)})
    reported = [r for r in rows if r['kg'] is not None]
    kg = sum(r['kg'] for r in reported)
    kwh = sum(r['kwh'] for r in reported)
    complete = bool(reported) and all(r['complete'] for r in reported)
    cost = sum(r['cost'] for r in reported) if complete and all(r['cost'] is not None for r in reported) else None
    summary = {'kg': kg, 'kwh': kwh, 'cost': cost, 'reported_hours': len(reported),
               'missing_hours': sum(r['finished'] and r['can_input'] and r['kg'] is None for r in rows),
               'cancelled_hours': sum(r['status'] == 'cancelled' for r in rows),
               'complete': complete, **metrics(kg if reported else None, kwh, cost, complete)}
    return {'day': day, 'mode': 'hourly', 'rows': rows, 'summary': summary, 'meter': current_device,
            'scope': 'Listrik seluruh pabrik / kg pelet jadi baik', 'billing': billing.tariff_info(config)}
