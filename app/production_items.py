"""Item snapshots, operational history and audited cancellation; no energy per item."""
import json
import re
import time
from datetime import date, datetime, timedelta

from . import production
from .energy import TZ

Error = production.ProductionError
MAX_LINES = 20
MAX_GRAMS = 1_000_000_000


def catalog(c, active_only=False, include_deleted=False):
    where = ' WHERE 1=1' if include_deleted else ' WHERE deleted_at IS NULL'
    if active_only:
        where += ' AND active=1 AND deleted_at IS NULL'
    return [dict(r) for r in c.execute('SELECT * FROM production_items' + where + ' ORDER BY name COLLATE NOCASE,id')]


def catalog_required(c):
    """Deleting every item must not silently re-enable legacy scalar reports."""
    return c.execute('SELECT 1 FROM production_items LIMIT 1').fetchone() is not None


def save_catalog(c, name, active, item_id=None):
    """Caller owns BEGIN IMMEDIATE. Never rename historical item snapshots."""
    name = name.strip() if isinstance(name, str) else ''
    if not name or len(name) > 80 or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise Error('Nama item wajib 1–80 karakter dalam satu baris.')
    if type(active) is not bool:
        raise Error('Status item tidak valid.')
    if item_id is not None and (type(item_id) is not int or not 1 <= item_id <= 2**63-1):
        raise Error('ID item tidak valid.')
    rows = catalog(c)
    if item_id is not None and not any(r['id'] == item_id for r in rows):
        raise Error('Item tidak ditemukan. Muat ulang daftar.')
    if any(r['id'] != item_id and r['name'].casefold() == name.casefold() for r in rows):
        raise Error('Nama item sudah ada. Gunakan nama pembeda.')
    if item_id is None:
        if len(rows) >= 100:
            raise Error('Maksimal 100 item. Kelola item yang sudah ada.')
        item_id = c.execute('INSERT INTO production_items(name,active,updated) VALUES (?,?,?)', (name, active, time.time())).lastrowid
    else:
        c.execute('UPDATE production_items SET name=?,active=?,updated=? WHERE id=?', (name, active, time.time(), item_id))
    return dict(c.execute('SELECT * FROM production_items WHERE id=?', (item_id,)).fetchone())


def record_lines(c, start):
    return [dict(r) for r in c.execute('SELECT item_id,item_name,grams FROM production_record_items WHERE start=? ORDER BY position', (start,))]


def validate_lines(c, lines, existing=None):
    if not isinstance(lines, list) or not 1 <= len(lines) <= MAX_LINES:
        raise Error('Isi 1–20 item untuk satu laporan.')
    preserved = {r['item_id']: r for r in (existing or [])}
    available = {r['id']: r for r in catalog(c)}
    result, seen = [], set()
    for line in lines:
        if not isinstance(line, dict):
            raise Error('Rincian item tidak valid.')
        item_id = line.get('item_id')
        if type(item_id) is not int or not 1 <= item_id <= 2**63-1 or item_id in seen:
            raise Error('Pilih item yang valid dan tidak berulang dalam satu laporan.')
        seen.add(item_id)
        if 'kg' in line:
            grams = production.parse_kg(line['kg'])
        else:
            grams = line.get('grams')
        if type(grams) is not int or not 0 <= grams <= MAX_GRAMS:
            raise Error('Berat item harus 0–1.000.000 kg, maksimal 3 desimal.')
        if item_id in preserved:
            name = preserved[item_id]['item_name']
        else:
            item = available.get(item_id)
            if not item or not item['active']:
                raise Error('Item sudah nonaktif atau tidak tersedia. Pilih item aktif kembali.')
            name = item['name']
        if 'item_name' in line and line['item_name'] != name:
            raise Error('Nama item berubah sejak dipilih. Pilih item kembali sebelum menyimpan.')
        result.append({'item_id': item_id, 'item_name': name, 'grams': grams})
    if sum(r['grams'] for r in result) > MAX_GRAMS:
        raise Error('Total seluruh item maksimal 1.000.000 kg per laporan.')
    return result


def write_lines(c, start, lines):
    c.execute('DELETE FROM production_record_items WHERE start=?', (start,))
    c.executemany('INSERT INTO production_record_items(start,position,item_id,item_name,grams) VALUES (?,?,?,?,?)',
                  [(start, index, r['item_id'], r['item_name'], r['grams']) for index, r in enumerate(lines)])


def cancel(c, start, expected_version, reason, actor, now=None):
    """No hard delete/revival: keep kg/items/original reporter; version and audit status."""
    now = time.time() if now is None else now
    reason = reason.strip() if isinstance(reason, str) else ''
    if not 5 <= len(reason) <= 500:
        raise Error('Pembatalan memerlukan alasan 5–500 karakter.')
    if type(start) is not int or not 0 <= start <= 2**63-1 or type(expected_version) is not int or not 1 <= expected_version < 2**63-1:
        raise Error('Identitas laporan atau versi tidak valid.')
    row = c.execute('SELECT * FROM production_hours WHERE start=?', (start,)).fetchone()
    if not row or row['version'] != expected_version or row['status'] != 'active':
        raise Error('Laporan berubah, sudah dibatalkan, atau tidak ditemukan. Muat ulang riwayat.')
    lines = json.dumps(record_lines(c, start))
    version = expected_version + 1
    c.execute("UPDATE production_hours SET status='cancelled',version=?,actor=?,source='web',updated=? WHERE start=?",
              (version, actor, now, start))
    c.execute('''INSERT INTO production_audit(start,version,before_grams,after_grams,actor,source,reason,created,
                 before_operator_id,before_operator_name,after_operator_id,after_operator_name,
                 before_items,after_items,before_status,after_status) VALUES (?,?,?,?,?,'web',?,?,?,?,?,?,?,?,?,'cancelled')''',
              (start, version, row['grams'], row['grams'], actor, reason, now,
               row['operator_id'], row['operator_name'], row['operator_id'], row['operator_name'], lines, lines, 'active'))
    return dict(c.execute('SELECT * FROM production_hours WHERE start=?', (start,)).fetchone())


# Normalize identities without rewriting old records or their audit/foreign keys.
HISTORY_RECORDS = '''WITH records AS (
        SELECT 'legacy:' || start AS record_ref, NULL AS entry_id, start,period_end,schedule_id,
            shift_number,operational_day,device,grams,version,actor,source,updated,operator_id,
            operator_name,reported_by,status,NULL AS created FROM production_hours
        UNION ALL
        SELECT 'entry:' || id,id,start,period_end,schedule_id,shift_number,operational_day,device,
            grams,version,actor,source,updated,operator_id,operator_name,reported_by,status,created
        FROM production_shift_entries) '''


def _history_range(start_day, end_day):
    try:
        if not all(isinstance(d, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', d) for d in (start_day, end_day)):
            raise ValueError()
        first, last = date.fromisoformat(start_day), date.fromisoformat(end_day)
        if not 0 <= (last-first).days <= 365:
            raise ValueError()
        start = int(datetime.combine(first, datetime.min.time(), TZ).timestamp())
        end = int(datetime.combine(last+timedelta(days=1), datetime.min.time(), TZ).timestamp())
    except (ValueError, TypeError, OverflowError):
        raise Error('Pilih rentang tanggal valid, maksimal 366 hari.')
    return start, end


def _history_scope(start_day, end_day, operator_id, item_id, status, reporter_id):
    """Shared WHERE clause, so the list and its totals can never cover different records."""
    start, end = _history_range(start_day, end_day)
    if status not in ('all', 'active', 'cancelled'):
        raise Error('Filter atau halaman riwayat tidak valid.')
    where, params = ['r.start>=?', 'r.start<?'], [start, end]
    for key, value in (('operator_id', operator_id), ('item_id', item_id)):
        if value is not None:
            if type(value) is not int or not 1 <= value <= 2**63-1:
                raise Error('Filter operator/item tidak valid.')
            if key == 'operator_id':
                where.append('r.operator_id=?'); params.append(value)
            else:
                where.append('''((r.entry_id IS NULL AND EXISTS (SELECT 1 FROM production_record_items i WHERE i.start=r.start AND i.item_id=?))
                    OR (r.entry_id IS NOT NULL AND EXISTS (SELECT 1 FROM production_entry_items i WHERE i.entry_id=r.entry_id AND i.item_id=?)))''')
                params.extend([value,value])
    if status != 'all':
        where.append('r.status=?'); params.append(status)
    if reporter_id is not None:
        if not isinstance(reporter_id, str) or not re.fullmatch(r'[1-9]\d{0,15}', reporter_id):
            raise Error('Identitas pelapor tidak valid.')
        prefix = f'telegram:{reporter_id}'
        where.append('(r.reported_by=? OR substr(r.reported_by,1,?)=?)')
        params.extend([prefix, len(prefix)+2, prefix+' ('])
    return ' AND '.join(where), params


def history_totals(c, start_day, end_day, operator_id=None, item_id=None, status='all', reporter_id=None):
    """Kg per production day over every matching record; cancelled input never counts."""
    clause, params = _history_scope(start_day, end_day, operator_id, item_id, status, reporter_id)
    rows = c.execute(HISTORY_RECORDS + '''SELECT COALESCE(r.operational_day,date(r.start,'unixepoch','+7 hours')) AS day,
        SUM(r.grams) AS grams, COUNT(*) AS entries FROM records r
        WHERE r.status='active' AND ''' + clause + ' GROUP BY 1 ORDER BY 1 DESC', params).fetchall()
    return {'days': [dict(r) for r in rows], 'grams': sum(r['grams'] for r in rows), 'entries': sum(r['entries'] for r in rows)}


def history(c, start_day, end_day, operator_id=None, item_id=None, status='all', reporter_id=None, limit=25, offset=0):
    """Actual records only. Own-report scope uses original reporter, not last editor."""
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 100000:
        raise Error('Filter atau halaman riwayat tidak valid.')
    from . import production_entries as entries
    clause, params = _history_scope(start_day, end_day, operator_id, item_id, status, reporter_id)
    total = c.execute(HISTORY_RECORDS+'SELECT COUNT(*) FROM records r WHERE '+clause, params).fetchone()[0]
    rows = [dict(r) for r in c.execute(HISTORY_RECORDS+'SELECT r.* FROM records r WHERE '+clause+' ORDER BY r.start DESC,r.entry_id DESC,r.record_ref DESC LIMIT ? OFFSET ?', [*params, limit, offset])]
    for row in rows:
        row['items'] = entries.lines(c,row['entry_id']) if row['entry_id'] is not None else record_lines(c, row['start'])
    return {'rows': rows, 'total': total, 'limit': limit, 'offset': offset}
