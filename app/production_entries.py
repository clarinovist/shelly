"""Independent additions to a shift. Caller holds BEGIN IMMEDIATE for every write."""
import hashlib
import json
import os
import re
import time
from contextlib import contextmanager
from decimal import Decimal
from functools import wraps

from . import production, production_items as items, production_shifts as shifts

Error = production.ProductionError


def lines(c, entry_id):
    return [dict(r) for r in c.execute('SELECT item_id,item_name,grams FROM production_entry_items WHERE entry_id=? ORDER BY position', (entry_id,))]


def get(c, entry_id):
    row = c.execute('SELECT * FROM production_shift_entries WHERE id=?', (entry_id,)).fetchone()
    if not row:
        raise Error('Input produksi tidak ditemukan. Muat ulang riwayat.')
    return {**dict(row), 'items': lines(c, entry_id), 'record_ref': f'entry:{entry_id}'}


def weight(c, grams, values, previous=None):
    if type(grams) is not int or not 0 <= grams <= items.MAX_GRAMS:
        raise Error('Berat tidak valid.')
    if values is None:
        normalized = previous or []
        if previous is None and items.catalog_required(c):
            raise Error('Pilih rincian item untuk input baru.')
    else:
        normalized = items.validate_lines(c, values, existing=previous)
    if normalized and sum(r['grams'] for r in normalized) != grams:
        raise Error('Total kg tidak cocok dengan rincian item. Koreksi melalui rincian item.')
    return normalized


def worker(c, operator_id, previous=None):
    if previous and (operator_id is None or operator_id == previous['operator_id']):
        return previous['operator_id'], previous['operator_name']
    if type(operator_id) is not int:
        raise Error('Pilih operator produksi aktif.')
    row = c.execute('SELECT id,name FROM production_workers WHERE id=? AND active=1 AND deleted_at IS NULL', (operator_id,)).fetchone()
    if not row:
        raise Error('Pilih operator produksi aktif.')
    return row['id'], row['name']


def period_snapshot(row):
    if row is None:
        return None
    return json.dumps({'day': row['operational_day'], 'start': row['start'], 'end': row['period_end'],
                       'schedule_id': row['schedule_id'], 'shift_number': row['shift_number']})


def _audit(c, current, previous, reason, now):
    c.execute('''INSERT INTO production_entry_audit(entry_id,version,before_grams,after_grams,
        before_operator_id,before_operator_name,after_operator_id,after_operator_name,
        before_items,after_items,before_status,after_status,actor,source,reason,created,before_period,after_period)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
        (current['id'], current['version'], previous['grams'] if previous else None, current['grams'],
         previous['operator_id'] if previous else None, previous['operator_name'] if previous else None,
         current['operator_id'], current['operator_name'], json.dumps(previous['items'] if previous else []),
         json.dumps(current['items']), previous['status'] if previous else None, current['status'],
         current['actor'], current['source'], reason, now, period_snapshot(previous), period_snapshot(current)))


def _write_lines(c, entry_id, values):
    c.execute('DELETE FROM production_entry_items WHERE entry_id=?', (entry_id,))
    c.executemany('INSERT INTO production_entry_items VALUES (?,?,?,?,?)',
                  [(entry_id, i, r['item_id'], r['item_name'], r['grams']) for i, r in enumerate(values)])


def automatic_stock_enabled():
    return os.environ.get('SHELLY_PRODUCTION_STOCK_AUTO') == 'true'


def atomic_entry_write(operation):
    @wraps(operation)
    def wrapped(c, *args, **kwargs):
        c.execute('SAVEPOINT production_entry_write')
        try:
            result = operation(c, *args, **kwargs)
            c.execute('RELEASE production_entry_write')
            return result
        except Exception:
            c.execute('ROLLBACK TO production_entry_write')
            c.execute('RELEASE production_entry_write')
            raise
    return wrapped


@contextmanager
def stock_errors():
    """Ledger rules raise plain ValueError; callers only translate production errors."""
    try:
        yield
    except Error:
        raise
    except ValueError as exc:
        raise Error(str(exc)) from exc


def _stock_outputs(c, values):
    """Map measured production item lines to reconciled stock articles."""
    if not values:
        return []
    result = []
    for line in values:
        article = c.execute('SELECT * FROM workflow_articles WHERE production_item_id=?',
                            (line['item_id'],)).fetchone()
        if (not article or not article['active'] or article['kind'] != 'product'
                or article['unit'] != 'kg' or article['grams_per_unit'] != '1000'):
            raise Error('Barang jadi belum siap untuk stok. Lengkapi barang aktif, satuan kg, dan saldo awal.')
        result.append((dict(article), format(Decimal(line['grams']) / 1000, 'f')))
    return result


def _stock_opening_guard(c, article, operational_day):
    from . import production_openings as openings
    if not openings.ready(c) or article['opening_quantity'] is None or openings.day(c, article['id']) is None:
        raise Error('Saldo awal barang jadi belum disiapkan.')
    try:
        openings.guard_date(c, article['id'], operational_day)
    except ValueError as exc:
        raise Error(str(exc)) from exc


def _precedes_opening(c, mapped, operational_day):
    """True when every article's opening balance already counts this production day."""
    from . import production_openings as openings
    starts = [openings.day(c, article['id']) for article, _ in mapped]
    return bool(starts) and all(start is not None and operational_day < start for start in starts)


def _has_stock_document(c, entry_id):
    return c.execute('SELECT 1 FROM workflow_documents WHERE linked_entry_id=?', (entry_id,)).fetchone() is not None


def _post_stock_entry(c, entry, values, *, force=False):
    """Post one production receipt exactly once inside the caller transaction."""
    if not (force or automatic_stock_enabled()) or not values:
        return
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_documents'").fetchone():
        return
    if _has_stock_document(c, entry['id']):
        return
    mapped = _stock_outputs(c, values)
    for article, _ in mapped:
        _stock_opening_guard(c, article, entry['operational_day'])
    from . import production_workflow_store as store, production_inventory as inventory
    body = {
        'kind': 'production', 'day': entry['operational_day'], 'operator_id': entry['operator_id'],
        'schedule_id': entry['schedule_id'], 'shift_number': entry['shift_number'],
        'source_entry_id': entry['id'], 'source_entry_version': entry['version'],
        'notes': 'Otomatis dari input produksi.',
        'lines': [{'article_id': article['id'], 'role': 'output', 'quantity': quantity, 'unit': 'kg'}
                  for article, quantity in mapped],
    }
    with stock_errors():
        document = store.create(c, body, entry['reported_by'],
                                f'production-stock-entry-{entry["id"]}-v{entry["version"]}')
        movements = inventory.movement_plan(c, document)
        inventory.post_movements(c, document['id'], movements)
        store.transition(c, document, 'posted', entry['actor'], 'Otomatis dari input produksi')


def _replace_stock_entry(c, previous, current, values):
    """Reverse the prior receipt and post the corrected production snapshot."""
    if not automatic_stock_enabled():
        return
    linked = c.execute("""SELECT * FROM workflow_documents WHERE linked_entry_id=? AND status='posted'
        AND json_extract(payload,'$.source_entry_id') IS NOT NULL AND request_key LIKE ?""",
        (previous['id'], f'production-stock-entry-{previous["id"]}-v%')).fetchone()
    active = current['status'] == 'active'
    mapped = _stock_outputs(c, values) if active else []
    if not linked:
        # Production before the opening day is already inside the opening balance.
        if active and not _precedes_opening(c, mapped, current['operational_day']):
            _post_stock_entry(c, current, values)
        return
    from . import production_workflow_store as store, production_inventory as inventory
    with stock_errors():
        document = store.get(c, linked['id'])
        inventory.reverse(c, document['id'], {article['id']: Decimal(quantity) for article, quantity in mapped})
    store.transition(c, document, 'cancelled', current['actor'], 'Otomatis: input produksi dikoreksi atau dibatalkan')
    if active:
        _post_stock_entry(c, current, values)


def sync_stock(c, entry_id):
    """Idempotently post an existing active production entry during reconciliation."""
    current = get(c, entry_id)
    if current['status'] != 'active':
        return None
    _post_stock_entry(c, current, current['items'], force=True)
    row = c.execute('SELECT id FROM workflow_documents WHERE linked_entry_id=?', (entry_id,)).fetchone()
    return row['id'] if row else None


@atomic_entry_write
def create(c, period, grams, actor, source, request_key, *, operator_id, items=None, reason='', now=None,
           stock_auto=True):
    now = time.time() if now is None else now
    if not isinstance(request_key, str) or not re.fullmatch(r'[A-Za-z0-9:_-]{12,160}', request_key):
        raise Error('Identitas pengiriman tidak valid. Mulai input baru.')
    reason = reason.strip() if isinstance(reason, str) else ''
    if len(reason) > 500:
        raise Error('Catatan maksimal 500 karakter.')
    # Compare the original request before mutable catalog/meter validation on a retry.
    identity = {k: period[k] for k in ('day','start','end','shift_number','schedule_id')}
    fingerprint = hashlib.sha256(json.dumps([identity, grams, operator_id, items, source, reason], sort_keys=True).encode()).hexdigest()
    prior = c.execute('SELECT id,request_fingerprint FROM production_shift_entries WHERE reported_by=? AND request_key=?', (actor, request_key)).fetchone()
    if prior:
        if fingerprint != prior['request_fingerprint']:
            raise Error('Pengiriman ini sudah digunakan untuk input berbeda. Muat ulang riwayat sebelum membuat input baru.')
        return get(c, prior['id'])
    p = shifts.resolve(c, period['day'], period['shift_number'], period['schedule_id'], now, allow_running=True)
    if any(period[k] != p[k] for k in ('start', 'end')):
        raise Error('Identitas shift berubah. Pilih shift kembali.')
    values = weight(c, grams, items)
    if stock_auto and automatic_stock_enabled():
        for article, _ in _stock_outputs(c, values):
            _stock_opening_guard(c, article, p['day'])
    operator_id, name = worker(c, operator_id)
    device = production.device_for_factory(c)
    # Existing legacy shift is one contribution; hourly overlap is never inferred.
    old = c.execute('SELECT * FROM production_hours WHERE start<? AND period_end>?', (p['end'], p['start'])).fetchall()
    if any(r['start'] != p['start'] or r['period_end'] != p['end'] or r['schedule_id'] != p['schedule_id'] for r in old):
        raise Error('Shift bertumpang tindih dengan laporan lama. Riwayat tidak dipindahkan otomatis.')
    meters = {r['device'] for r in old}
    meters.update(r[0] for r in c.execute('SELECT DISTINCT device FROM production_shift_entries WHERE start=?', (p['start'],)))
    if meters and meters != {device}:
        raise Error('Meter shift berbeda dari pilihan sekarang. Hubungi admin; listrik tidak digabung antar meter.')
    entry_id = c.execute('''INSERT INTO production_shift_entries(start,period_end,schedule_id,shift_number,
        operational_day,device,grams,operator_id,operator_name,reported_by,actor,source,version,status,
        created,updated,request_key,request_fingerprint) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,'active',?,?,?,?)''',
        (p['start'],p['end'],p['schedule_id'],p['shift_number'],p['day'],device,grams,operator_id,name,
         actor,actor,source,now,now,request_key,fingerprint)).lastrowid
    _write_lines(c, entry_id, values)
    result = get(c, entry_id)
    _audit(c, result, None, reason, now)
    if stock_auto:
        _post_stock_entry(c, result, values)
    return result


@atomic_entry_write
def revise(c, entry_id, grams, actor, expected_version, reason, *, operator_id=None, items=None, cancel=False,
           period=None, now=None, workflow_document_id=None):
    from .production_batches import guard_linked_edit
    guard_linked_edit(c, entry_id, workflow_document_id, allow_automatic_stock=automatic_stock_enabled())
    now = time.time() if now is None else now
    reason = reason.strip() if isinstance(reason, str) else ''
    if not 5 <= len(reason) <= 500:
        raise Error('Koreksi/pembatalan memerlukan alasan 5–500 karakter.')
    prior = get(c, entry_id)
    if type(expected_version) is not int or prior['version'] != expected_version or prior['status'] != 'active':
        raise Error('Input berubah atau sudah dibatalkan. Muat ulang riwayat.')
    target = None
    if period is not None:
        target = shifts.resolve(c, period['day'], period['shift_number'], period['schedule_id'], now, allow_running=True)
        if any(period.get(key) != target[key] for key in ('start', 'end')):
            raise Error('Identitas shift berubah. Pilih tanggal/shift kembali.')
    if cancel:
        values, grams = prior['items'], prior['grams']
        operator_id, name = prior['operator_id'], prior['operator_name']
    else:
        values = weight(c, grams, items, prior['items'])
        operator_id, name = worker(c, operator_id, prior)
        if automatic_stock_enabled():
            operation_day = target['day'] if target else prior['operational_day']
            mapped = _stock_outputs(c, values)
            if _has_stock_document(c, entry_id) or not _precedes_opening(c, mapped, operation_day):
                for article, _ in mapped:
                    _stock_opening_guard(c, article, operation_day)
    if target and target['start'] != prior['start']:
        legacy = c.execute('SELECT * FROM production_hours WHERE start<? AND period_end>?',
                           (target['end'], target['start'])).fetchall()
        if any(row['start'] != target['start'] or row['period_end'] != target['end'] or
               row['schedule_id'] != target['schedule_id'] for row in legacy):
            raise Error('Shift tujuan bertumpang tindih dengan laporan lama. Pilih periode lain.')
        meters = {row['device'] for row in legacy}
        meters.update(r[0] for r in c.execute('SELECT DISTINCT device FROM production_shift_entries WHERE start=? AND id<>?',
                                               (target['start'], entry_id)))
        if meters and meters != {prior['device']}:
            raise Error('Meter shift tujuan berbeda. Pilih periode dengan meter yang sama.')
    target = target or {'start': prior['start'], 'end': prior['period_end'], 'schedule_id': prior['schedule_id'],
                        'shift_number': prior['shift_number'], 'day': prior['operational_day']}
    c.execute('''UPDATE production_shift_entries SET start=?,period_end=?,schedule_id=?,shift_number=?,operational_day=?,
        grams=?,operator_id=?,operator_name=?,actor=?,source='web',version=version+1,status=?,updated=? WHERE id=?''',
        (target['start'],target['end'],target['schedule_id'],target['shift_number'],target['day'],
         grams,operator_id,name,actor,'cancelled' if cancel else 'active',now,entry_id))
    _write_lines(c, entry_id, values)
    result = get(c, entry_id)
    _audit(c, result, prior, reason, now)
    _replace_stock_entry(c, prior, result, values)
    return result


def aggregate(records):
    """One shift aggregate, never one energy charge per entry."""
    active = [r for r in records if r['status'] == 'active']
    values = {}
    for record in active:
        for line in record['items']:
            key = (line['item_id'], line['item_name'])
            values.setdefault(key, {**line, 'grams': 0})['grams'] += line['grams']
    def names(key):
        return ' · '.join(dict.fromkeys(r[key] for r in active if r[key])) or None
    return {'kg':sum(r['grams'] for r in active)/1000 if active else None,
            'status':'active' if active else 'cancelled' if records else 'missing',
            'entry_count':len(active), 'cancelled_entries':len(records)-len(active),
            'items':list(values.values()), 'operator_id':active[0]['operator_id'] if len(active)==1 else None,
            'operator_name':names('operator_name'), 'reported_by':names('reported_by'),
            'actor':names('actor'), 'source':names('source'),
            'updated':max((r['updated'] for r in records),default=None), 'version':0}
