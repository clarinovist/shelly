"""Article identity and exact append-only inventory, independent of energy kg."""
import json
import re
import time
from decimal import Decimal

from .production_workflow_models import clean_text
from .production_quantities import canonical


def require_transaction(c):
    if not c.in_transaction:
        raise ValueError('Transaksi atomik diperlukan.')


def articles(c):
    return [dict(r) for r in c.execute('SELECT * FROM workflow_articles ORDER BY code COLLATE NOCASE,id')]


def article(c, identity):
    if type(identity) is not int or not 1 <= identity <= 2**63 - 1:
        raise ValueError('ID barang tidak valid.')
    row = c.execute('SELECT * FROM workflow_articles WHERE id=?', (identity,)).fetchone()
    if not row:
        raise ValueError('Barang tidak ditemukan.')
    return dict(row)


def generate_article_code(c):
    """Caller owns BEGIN IMMEDIATE; skip existing codes, including inactive goods."""
    number = c.execute('SELECT COALESCE(MAX(id),0)+1 FROM workflow_articles').fetchone()[0]
    while True:
        code = f'BRG-{number:06d}'
        if not c.execute('SELECT 1 FROM workflow_articles WHERE code=? COLLATE NOCASE', (code,)).fetchone():
            return code
        number += 1


def save_article(c, code, name, kind, actor, article_id=None, expected_version=None, active=True, unit=None):
    require_transaction(c)
    before = article(c, article_id) if article_id is not None else None
    if unit not in (None, 'kg'):
        raise ValueError('Satuan pendaftaran baru harus kg.')
    if unit and before and before['unit'] not in (None, unit):
        raise ValueError('Satuan lama berbeda; perlu rekonsiliasi terpisah.')
    if unit and before and before['grams_per_unit'] not in (None, '1000'):
        raise ValueError('Konversi lama berbeda; perlu rekonsiliasi terpisah.')
    if code is None or code == '':
        code = before['code'] if before else generate_article_code(c)
    if not isinstance(code, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', code):
        raise ValueError('Kode 1–40 huruf/angka, tanda hubung atau garis bawah.')
    if not isinstance(name, str) or not 1 <= len(clean_text(name)) <= 80:
        raise ValueError('Nama barang wajib 1–80 karakter.')
    if kind not in ('material', 'product', 'afal') or type(active) is not bool:
        raise ValueError('Jenis/status barang tidak valid.')
    if c.execute('SELECT id FROM workflow_articles WHERE code=? COLLATE NOCASE AND id!=?', (code, article_id or 0)).fetchone():
        raise ValueError('Kode barang sudah digunakan.')
    if before:
        if type(expected_version) is not int or before['version'] != expected_version:
            raise ValueError('Barang berubah; muat ulang daftar.')
        if before['kind'] != kind or before['code'] != code:
            raise ValueError('Kode dan jenis barang tidak dapat diganti; buat identitas baru.')
        c.execute('UPDATE workflow_articles SET name=?,active=?,version=version+1 WHERE id=?', (clean_text(name), active, article_id))
    else:
        article_id = c.execute('INSERT INTO workflow_articles(code,name,kind,active) VALUES (?,?,?,?)', (code, clean_text(name), kind, active)).lastrowid
    if unit:
        c.execute('UPDATE workflow_articles SET unit=?,grams_per_unit=? WHERE id=?', (unit, '1000', article_id))
    after = article(c, article_id)
    c.execute('INSERT INTO workflow_catalog_audit(article_id,actor,before_value,after_value,created) VALUES (?,?,?,?,?)',
              (article_id, actor, json.dumps(before) if before else None, json.dumps(after), time.time()))
    return after


def balance(c, current):
    if not current['unit'] or current['opening_quantity'] is None:
        return None
    opening = Decimal(canonical(current['opening_quantity']))
    rows = c.execute('SELECT unit,quantity FROM workflow_movements WHERE article_id=?', (current['id'],)).fetchall()
    if any(r['unit'] != current['unit'] for r in rows):
        raise ValueError('Satuan ledger berbeda; rekonsiliasi diperlukan.')
    return opening + sum((Decimal(r['quantity']) for r in rows), Decimal(0))


def balances(c):
    from .production_openings import day
    return [{**r, 'opening_day': day(c, r['id']), 'balance': format(value.normalize(), 'f') if value is not None else None,
             'ready': value is not None} for r in articles(c) for value in (balance(c, r),)]


def movement_plan(c, document):
    from .production_openings import guard_date
    result = []
    for line in document['payload']['lines']:
        current = article(c, line['article_id'])
        guard_date(c, current['id'], document['day'])
        if not current['active'] or current['version'] != line['article_version']:
            raise ValueError('Barang berubah/nonaktif; perbarui draf sebelum membukukan.')
        if not current['unit'] or current['unit'] != line['unit'] or line['quantity'] is None:
            raise ValueError('Satuan/jumlah belum direkonsiliasi; data tetap draf.')
        available = balance(c, current)
        if available is None:
            raise ValueError('Saldo awal belum direkonsiliasi; data tetap draf.')
        amount = Decimal(line['quantity'])
        outgoing = document['kind'] == 'shipment' or (document['kind'] == 'production' and line['role'] in ('material', 'additional'))
        delta = -amount if outgoing else amount
        if available + delta < 0:
            raise ValueError(f'Stok {current["code"]} tidak cukup.')
        result = [*result, {'article_id': current['id'], 'unit': current['unit'], 'quantity': format(delta, 'f')}]
    return result


def post_movements(c, document_id, movements):
    require_transaction(c)
    c.executemany('INSERT INTO workflow_movements(document_id,article_id,unit,quantity,created) VALUES (?,?,?,?,?)',
                  [(document_id, r['article_id'], r['unit'], r['quantity'], time.time()) for r in movements])


def movement_history(c, identity, limit, offset):
    """One article's ledger page, newest first; shared by the dashboard and the warehouse app."""
    current = article(c, identity)
    total = c.execute('SELECT COUNT(*) FROM workflow_movements WHERE article_id=?', (identity,)).fetchone()[0]
    offset = min(offset, max(0, ((total - 1) // limit) * limit))
    rows = [dict(r) for r in c.execute('''SELECT m.*, d.day, d.kind, d.status AS document_status
        FROM workflow_movements m JOIN workflow_documents d ON d.id=m.document_id
        WHERE m.article_id=? ORDER BY m.id DESC LIMIT ? OFFSET ?''', (identity, limit, offset))]
    return {'article': current, 'rows': rows, 'total': total, 'offset': offset, 'limit': limit}


def reverse(c, document_id, incoming=None):
    """Append reversals; `incoming` is what the same transaction posts right after.

    Goods already shipped only block a correction when the net result is negative,
    so {article_id: Decimal} replacements count towards the balance check.
    """
    require_transaction(c)
    incoming = incoming or {}
    rows = [dict(r) for r in c.execute('SELECT * FROM workflow_movements WHERE document_id=? AND reversal_of IS NULL ORDER BY id', (document_id,))]
    for r in rows:
        current = article(c, r['article_id'])
        available = balance(c, current)
        if current['unit'] != r['unit'] or available is None:
            raise ValueError('Satuan barang berubah; pembatalan ditolak.')
        remaining = available - Decimal(r['quantity']) + incoming.get(r['article_id'], Decimal(0))
        if remaining < 0:
            raise ValueError(f'Stok {current["code"]} sudah terpakai atau dikirim; hasilnya akan minus '
                             f'{format(-remaining, "f")} {current["unit"]}. Batalkan pengiriman terkait atau perbaiki jumlahnya.')
    c.executemany('INSERT INTO workflow_movements(document_id,article_id,unit,quantity,reversal_of,created) VALUES (?,?,?,?,?,?)',
                  [(document_id, r['article_id'], r['unit'], format(-Decimal(r['quantity']), 'f'), r['id'], time.time()) for r in rows])
