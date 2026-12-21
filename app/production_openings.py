"""Explicit dated opening stock. Installer is never called by startup/GET."""
from datetime import date, datetime
import json
import time

from .energy import TZ
from . import production_inventory as inventory, production_workflow_store as store
from .production_quantities import canonical


def ready(c):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_opening_dates'").fetchone() is not None


def install(c):
    """Only approved migration or disposable harness calls this additive installer."""
    from .production_workflow_schema import ready as workflow_ready
    if not workflow_ready(c):
        raise ValueError('Penyimpanan workflow harus disiapkan lebih dahulu.')
    c.execute('CREATE TABLE IF NOT EXISTS workflow_opening_dates (article_id INTEGER PRIMARY KEY REFERENCES workflow_articles(id), day TEXT NOT NULL)')


def day(c, identity):
    if not ready(c):
        return None
    row = c.execute('SELECT day FROM workflow_opening_dates WHERE article_id=?', (identity,)).fetchone()
    return row['day'] if row else None


def save(c, identity, version, start_day, quantity, actor, reason):
    from .production_workflow_posting import atomic
    with atomic(c):
        if not ready(c):
            raise ValueError('Penyimpanan saldo awal bertanggal belum disiapkan.')
        current = inventory.article(c, identity)
        if type(version) is not int or version != current['version']:
            raise ValueError('Barang berubah; muat ulang sebelum menyimpan saldo awal.')
        if current['unit'] != 'kg' or current['grams_per_unit'] != '1000':
            raise ValueError('Pastikan satuan kg dan konversi barang telah diverifikasi.')
        if c.execute('SELECT 1 FROM workflow_movements WHERE article_id=?', (identity,)).fetchone():
            raise ValueError('Barang sudah memiliki mutasi; saldo awal tidak boleh ditimpa.')
        if not isinstance(start_day, str) or date.fromisoformat(start_day).isoformat() != start_day or start_day > datetime.now(TZ).date().isoformat():
            raise ValueError('Tanggal saldo awal harus valid dan tidak di masa depan.')
        reason = store.reason_text(reason)
        quantity = canonical(quantity)
        previous = {**current, 'opening_day': day(c, identity)}
        c.execute('UPDATE workflow_articles SET opening_quantity=?,version=version+1 WHERE id=?', (quantity, identity))
        c.execute('INSERT INTO workflow_opening_dates(article_id,day) VALUES (?,?) ON CONFLICT(article_id) DO UPDATE SET day=excluded.day', (identity, start_day))
        after = {**inventory.article(c, identity), 'opening_day': start_day}
        c.execute('INSERT INTO workflow_catalog_audit(article_id,actor,before_value,after_value,created) VALUES (?,?,?,?,?)',
                  (identity, actor, json.dumps(previous), json.dumps({**after, 'opening_reason': reason}), time.time()))
        return after


def history(c, identity, limit=10, offset=0):
    inventory.article(c, identity)
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 100000:
        raise ValueError('Halaman saldo awal tidak valid.')
    where = "article_id=? AND json_type(after_value,'$.opening_reason') IS NOT NULL"
    total = c.execute('SELECT COUNT(*) FROM workflow_catalog_audit WHERE ' + where, (identity,)).fetchone()[0]
    offset = min(offset, max(0, ((total - 1) // limit) * limit))
    rows = [{**dict(r), 'before_value': json.loads(r['before_value']), 'after_value': json.loads(r['after_value'])}
            for r in c.execute('SELECT * FROM workflow_catalog_audit WHERE ' + where + ' ORDER BY id DESC LIMIT ? OFFSET ?', (identity, limit, offset))]
    return {'rows': rows, 'total': total, 'offset': offset, 'limit': limit}


def guard_date(c, identity, document_day):
    if not ready(c):
        return  # Compatibility for previously reconciled v1 installations.
    start = day(c, identity)
    if start is None or document_day < start:
        raise ValueError('Tanggal transaksi mendahului saldo awal atau tanggal saldo awal belum diisi.')
