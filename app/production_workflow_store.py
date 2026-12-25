"""Versioned documents and immutable audit. Caller owns BEGIN IMMEDIATE."""
import hashlib
import json
import re
import time
from datetime import date

from . import production_inventory as inventory, production_workflow_schema as schema
from .production_workflow_models import DocumentInput, clean_text


def get(c, identity):
    if type(identity) is not int or not 1 <= identity <= 2**63 - 1:
        raise ValueError('ID dokumen tidak valid.')
    row = c.execute('SELECT * FROM workflow_documents WHERE id=?', (identity,)).fetchone()
    if not row:
        raise ValueError('Dokumen tidak ditemukan.')
    return {**dict(row), 'payload': json.loads(row['payload'])}


def snapshot(c, body):
    body = DocumentInput.model_validate(body)
    lines = []
    for line in body.lines:
        current = inventory.article(c, line.article_id)
        required_kind = 'material' if line.role in ('material', 'additional') else 'product' if line.role == 'output' else 'afal'
        if not current['active'] or current['kind'] != required_kind:
            raise ValueError('Barang nonaktif atau jenisnya tidak sesuai peran baris.')
        if line.unit is not None and current['unit'] is not None and line.unit != current['unit']:
            raise ValueError('Satuan input berbeda dengan barang; rekonsiliasi diperlukan.')
        lines = [*lines, {**line.model_dump(), 'code': current['code'], 'name': current['name'],
                         'unit': line.unit or current['unit'], 'article_version': current['version']}]
    return {**body.model_dump(mode='json'), 'lines': lines}


def record_audit(c, current, before, actor, reason):
    c.execute('INSERT INTO workflow_audit(document_id,version,actor,reason,before_value,after_value,created) VALUES (?,?,?,?,?,?,?)',
              (current['id'], current['version'], actor, reason, json.dumps(before) if before else None, json.dumps(current), time.time()))


def create(c, body, actor, request_key):
    inventory.require_transaction(c)
    body = DocumentInput.model_validate(body)
    if not isinstance(request_key, str) or not re.fullmatch(r'[A-Za-z0-9:_-]{12,160}', request_key):
        raise ValueError('Identitas pengiriman tidak valid.')
    # Keep pre-ManPro retry fingerprints stable when additive fields are absent.
    excluded = {'afal_kg': True} if body.afal_kg is None else {}
    excluded['lines'] = {i: {'unit'} for i, line in enumerate(body.lines) if line.unit is None}
    if body.source_entry_id is None:
        excluded.update(source_entry_id=True, source_entry_version=True)
    fingerprint = hashlib.sha256(body.model_dump_json(exclude=excluded).encode()).hexdigest()
    prior = c.execute('SELECT id,fingerprint FROM workflow_documents WHERE reported_by=? AND request_key=?', (actor, request_key)).fetchone()
    if prior:
        if prior['fingerprint'] != fingerprint:
            raise ValueError('Identitas pengiriman sudah dipakai untuk isi berbeda.')
        return get(c, prior['id'])
    payload = snapshot(c, body)
    if body.source_entry_id is not None:
        from .production_inventory_sources import validate
        payload['source_snapshot'] = validate(c, body)
    now = time.time()
    identity = c.execute('''INSERT INTO workflow_documents(kind,day,status,payload,reported_by,actor,request_key,fingerprint,created,updated)
        VALUES (?,?,'draft',?,?,?,?,?,?,?)''',
        (body.kind, body.day.isoformat(), json.dumps(payload), actor, actor, request_key, fingerprint, now, now)).lastrowid
    if body.source_entry_id is not None:
        c.execute('UPDATE workflow_documents SET linked_entry_id=? WHERE id=?', (body.source_entry_id, identity))
    current = get(c, identity)
    record_audit(c, current, None, actor, 'Draf dari laporan produksi' if body.source_entry_id else 'Draf baru')
    return current


def checked(c, identity, version, statuses=('draft',)):
    inventory.require_transaction(c)
    current = get(c, identity)
    if type(version) is not int or current['version'] != version or current['status'] not in statuses:
        raise ValueError('Dokumen berubah atau status tidak sesuai; muat ulang riwayat.')
    return current


def reason_text(reason):
    if not isinstance(reason, str) or not 5 <= len(clean_text(reason)) <= 500:
        raise ValueError('Alasan wajib 5–500 karakter.')
    return clean_text(reason)


def revise(c, identity, body, actor, version, reason):
    current = checked(c, identity, version)
    reason = reason_text(reason)
    body = DocumentInput.model_validate(body)
    if body.kind != current['kind']:
        raise ValueError('Jenis dokumen tidak dapat diganti.')
    if current['payload'].get('afal_kg') is not None and 'afal_kg' not in body.model_fields_set:
        raise ValueError('Muat ulang aplikasi sebelum mengoreksi afal manual; nilai tidak dihapus oleh klien lama.')
    prior_units = {line['article_id']: line['unit'] for line in current['payload']['lines']}
    for line in body.lines:
        if prior_units.get(line.article_id) and 'unit' not in line.model_fields_set and inventory.article(c, line.article_id)['unit'] is None:
            raise ValueError('Muat ulang aplikasi sebelum mengoreksi satuan eksplisit pada dokumen.')
    if body.source_entry_id != current['payload'].get('source_entry_id') or body.source_entry_version != current['payload'].get('source_entry_version'):
        raise ValueError('Hubungan/versi laporan sumber tidak boleh diganti; batalkan draf lalu pilih ulang sumber.')
    payload = snapshot(c, body)
    if body.source_entry_id is not None:
        from .production_inventory_sources import validate
        payload['source_snapshot'] = validate(c, body, identity)
    c.execute('UPDATE workflow_documents SET day=?,payload=?,actor=?,version=version+1,updated=? WHERE id=?',
              (body.day.isoformat(), json.dumps(payload), actor, time.time(), identity))
    revised = get(c, identity)
    record_audit(c, revised, current, actor, reason)
    return revised


def transition(c, current, status, actor, reason, linked_entry_id=None):
    link = linked_entry_id or current['linked_entry_id']
    if status == 'cancelled' and current['payload'].get('source_entry_id') is not None:
        link = None  # Source snapshot/audit retained; original report is not cancelled.
    c.execute('UPDATE workflow_documents SET status=?,actor=?,version=version+1,updated=?,linked_entry_id=? WHERE id=?',
              (status, actor, time.time(), link, current['id']))
    revised = get(c, current['id'])
    record_audit(c, revised, current, actor, reason)
    return revised


def audit(c, identity, limit=100, offset=0):
    get(c, identity)
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError('Halaman audit tidak valid.')
    return [{**dict(r), 'before_value': json.loads(r['before_value']) if r['before_value'] else None,
             'after_value': json.loads(r['after_value'])} for r in c.execute(
        'SELECT * FROM workflow_audit WHERE document_id=? ORDER BY version DESC LIMIT ? OFFSET ?', (identity, limit, offset))]


# 'stock' is every document recorded for stock itself: all kinds except copies of production reports.
STOCK_ONLY = 'stock'


def filter_sql(kind=None, status=None, start_day=None, end_day=None, shift_number=None, product_id=None):
    if kind not in (None, STOCK_ONLY, *schema.DOCUMENT_KINDS) or status not in (None, 'draft', 'posted', 'cancelled'):
        raise ValueError('Filter dokumen tidak valid.')
    if shift_number is not None and (type(shift_number) is not int or not 1 <= shift_number <= 3):
        raise ValueError('Shift tidak valid.')
    if product_id is not None and (type(product_id) is not int or not 1 <= product_id <= 2**63 - 1):
        raise ValueError('Produk tidak valid.')
    for day in (start_day, end_day):
        if day is not None and (not isinstance(day, str) or date.fromisoformat(day).isoformat() != day):
            raise ValueError('Tanggal filter tidak valid.')
    if start_day and end_day and start_day > end_day:
        raise ValueError('Rentang tanggal terbalik.')
    clauses = tuple((clause, value) for clause, value in (
        ('kind!=?' if kind == STOCK_ONLY else 'kind=?', 'production' if kind == STOCK_ONLY else kind), ('status=?', status), ('day>=?', start_day), ('day<=?', end_day),
        ("json_extract(payload,'$.shift_number')=?", shift_number),
        ("EXISTS (SELECT 1 FROM json_each(payload,'$.lines') WHERE json_extract(value,'$.role') IN ('output','adjustment') AND json_extract(value,'$.article_id')=?)", product_id),
    ) if value is not None)
    return ' AND '.join(clause for clause, _ in clauses) or '1=1', tuple(value for _, value in clauses)


def listing(c, kind=None, status=None, start_day=None, end_day=None, limit=25, offset=0, shift_number=None, product_id=None):
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 100000:
        raise ValueError('Halaman dokumen tidak valid.')
    where, params = filter_sql(kind, status, start_day, end_day, shift_number, product_id)
    total = c.execute('SELECT COUNT(*) FROM workflow_documents WHERE ' + where, params).fetchone()[0]
    offset = min(offset, max(0, ((total - 1) // limit) * limit))
    ids = c.execute('SELECT id FROM workflow_documents WHERE ' + where + ' ORDER BY day DESC,id DESC LIMIT ? OFFSET ?', (*params, limit, offset)).fetchall()
    return {'rows': [get(c, r['id']) for r in ids], 'total': total, 'limit': limit, 'offset': offset}


def summary(c):
    row = c.execute('''SELECT COUNT(*) AS total,
        SUM(CASE WHEN status='draft' THEN 1 ELSE 0 END) AS draft_count,
        SUM(CASE WHEN kind='production' AND status!='cancelled' AND linked_entry_id IS NULL THEN 1 ELSE 0 END) AS unlinked_production
        FROM workflow_documents''').fetchone()
    return {key: row[key] or 0 for key in row.keys()}
