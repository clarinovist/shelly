"""Warehouse-app domain: goods receipts, shipments and reasoned stock adjustments.

Every function expects the caller to own BEGIN IMMEDIATE. Posting is immediate (no admin
approval) and gated only by SHELLY_GUDANG_POSTING; the ledger is append-only, so an
adjustment is a new movement and never overwrites an opening quantity or old movement.
"""
import hashlib
import json
import re
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation

from .energy import TZ
from . import production_inventory as inventory, production_openings as openings
from . import production_workflow_posting as posting, production_workflow_schema as schema
from . import production_workflow_store as store
from .production_quantities import canonical
from .production_workflow_models import DocumentInput

clock = time.time
SHIPMENT_REASON = 'Kiriman dari aplikasi gudang'
RECEIPT_REASON = 'Barang masuk dari aplikasi gudang'
BALANCE_PATTERN = r'^[0-9]{1,15}(?:\.[0-9]{1,6})?$'
DISABLED = 'Pembukuan gudang belum diaktifkan; tidak ada data yang disimpan.'
KEY_REUSED = 'Identitas pengiriman sudah dipakai untuk isi berbeda.'
NOT_PREPARED = 'Penyesuaian stok belum disiapkan melalui migrasi yang disetujui.'
STALE_STOCK = 'Stok berubah; muat ulang sebelum menyesuaikan.'


def actor(username):
    return f'{posting.GUDANG_PREFIX}{username}'


def today(now):
    return datetime.fromtimestamp(now, TZ).date().isoformat()


def plain(value):
    return format(value.normalize(), 'f')


def require_ledger_open():
    if not posting.gudang_posting_enabled():
        raise ValueError(DISABLED)


def require_adjustment_storage(c):
    if not schema.adjustments_ready(c):
        raise ValueError(NOT_PREPARED)


def prior_document(c, who, request_key):
    row = c.execute('SELECT id FROM workflow_documents WHERE reported_by=? AND request_key=?', (who, request_key)).fetchone()
    return store.get(c, row['id']) if row else None


def opening_allows(c, article_id, day):
    try:
        openings.guard_date(c, article_id, day)
    except ValueError:
        return False
    return True


def article_view(c, row, day):
    try:
        value = inventory.balance(c, row)
    except ValueError:
        value = None  # Mixed ledger units: shown as not ready instead of breaking the whole list.
    return {'id': row['id'], 'code': row['code'], 'name': row['name'], 'kind': row['kind'], 'unit': row['unit'],
            'version': row['version'], 'balance': plain(value) if value is not None else None,
            'ready': value is not None and opening_allows(c, row['id'], day)}


def stock_view(c, day):
    return [article_view(c, row, day) for row in inventory.articles(c) if row['active']]


def post_stock_document(c, username, request_key, kind, role, reason, lines, header, now):
    """Create and post one stock document atomically; a retry returns the first document untouched."""
    require_ledger_open()
    who = actor(username)
    prior = prior_document(c, who, request_key)
    if prior and prior['kind'] != kind:
        raise ValueError(KEY_REUSED)
    body = DocumentInput.model_validate({
        'kind': kind, 'day': prior['day'] if prior else today(now), **header,
        'lines': [{'article_id': line['article_id'], 'role': role, 'quantity': line['quantity']} for line in lines]})
    with posting.atomic(c):
        document = store.create(c, body, who, request_key)
        if prior:
            return document
        inventory.post_movements(c, document['id'], inventory.movement_plan(c, document))
        return store.transition(c, document, 'posted', who, reason)


def ship(c, username, request_key, lines, customer, reference, notes, now):
    """Finished goods leave the warehouse."""
    header = {'customer': customer, 'reference': reference, 'notes': notes}
    return post_stock_document(c, username, request_key, 'shipment', 'output', SHIPMENT_REASON, lines, header, now)


def receive(c, username, request_key, lines, reference, notes, now):
    """Raw material arrives at the warehouse."""
    header = {'reference': reference, 'notes': notes}
    return post_stock_document(c, username, request_key, 'receipt', 'material', RECEIPT_REASON, lines, header, now)


def exact_decimal(text):
    if not isinstance(text, str) or not re.fullmatch(BALANCE_PATTERN, text):
        raise ValueError('Saldo yang dilihat tidak valid.')
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise ValueError('Saldo yang dilihat tidak valid.') from exc


def adjustment_fingerprint(article_id, counted, reason, expected):
    return hashlib.sha256(json.dumps([article_id, plain(counted), reason, plain(expected)]).encode()).hexdigest()


def replay_adjustment(prior, fingerprint):
    if prior['kind'] != 'adjustment' or prior['fingerprint'] != fingerprint:
        raise ValueError(KEY_REUSED)
    return prior


def adjustable_article(c, article_id, expected_version, day):
    current = inventory.article(c, article_id)
    if not current['active']:
        raise ValueError('Barang nonaktif; stok tidak diubah.')
    if current['version'] != expected_version:
        raise ValueError('Barang berubah; muat ulang sebelum menyesuaikan.')
    if not current['unit']:
        raise ValueError('Satuan barang belum direkonsiliasi; stok tidak diubah.')
    available = inventory.balance(c, current)
    if available is None:
        raise ValueError('Saldo awal belum direkonsiliasi; stok tidak diubah.')
    openings.guard_date(c, current['id'], day)
    return current, available


def adjustment_payload(current, day, reason, available, counted, delta):
    line = {'article_id': current['id'], 'role': 'adjustment', 'quantity': plain(delta), 'unit': current['unit'],
            'code': current['code'], 'name': current['name'], 'article_version': current['version']}
    return {'kind': 'adjustment', 'day': day, 'reference': '', 'customer': '', 'notes': '', 'reason': reason,
            'previous': plain(available), 'counted': plain(counted), 'delta': plain(delta), 'lines': [line]}


def record_adjustment(c, who, request_key, fingerprint, payload):
    now = time.time()
    identity = c.execute('''INSERT INTO workflow_documents(kind,day,status,payload,reported_by,actor,request_key,fingerprint,created,updated)
        VALUES ('adjustment',?,'posted',?,?,?,?,?,?,?)''',
        (payload['day'], json.dumps(payload), who, who, request_key, fingerprint, now, now)).lastrowid
    document = store.get(c, identity)
    store.record_audit(c, document, None, who, payload['reason'])
    line = payload['lines'][0]
    inventory.post_movements(c, identity, [{'article_id': line['article_id'], 'unit': line['unit'], 'quantity': line['quantity']}])
    return document


def adjust(c, username, request_key, article_id, expected_version, expected_balance, counted, reason, now):
    """Book (counted - current balance) as one new movement; the reason is mandatory."""
    require_ledger_open()
    require_adjustment_storage(c)
    who = actor(username)
    reason = store.reason_text(reason)
    counted_value = Decimal(canonical(counted))
    expected = exact_decimal(expected_balance)
    fingerprint = adjustment_fingerprint(article_id, counted_value, reason, expected)
    prior = prior_document(c, who, request_key)
    if prior:
        return replay_adjustment(prior, fingerprint)
    day = today(now)
    with posting.atomic(c):
        current, available = adjustable_article(c, article_id, expected_version, day)
        if available != expected:
            raise ValueError(STALE_STOCK)
        delta = counted_value - available
        if delta == 0:
            raise ValueError('Tidak ada selisih; stok tidak diubah.')
        payload = adjustment_payload(current, day, reason, available, counted_value, delta)
        return record_adjustment(c, who, request_key, fingerprint, payload)


def history(c, kind, limit, offset):
    """Only documents created by the warehouse app, newest first."""
    where, params = ('reported_by GLOB ?', [f'{posting.GUDANG_PREFIX}*'])
    if kind is not None:
        where, params = (where + ' AND kind=?', [*params, kind])
    total = c.execute('SELECT COUNT(*) FROM workflow_documents WHERE ' + where, params).fetchone()[0]
    ids = c.execute('SELECT id FROM workflow_documents WHERE ' + where + ' ORDER BY id DESC LIMIT ? OFFSET ?',
                    (*params, limit, offset)).fetchall()
    return {'rows': [store.get(c, row['id']) for row in ids], 'total': total, 'limit': limit, 'offset': offset}
