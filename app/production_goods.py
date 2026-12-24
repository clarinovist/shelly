"""One goods-management boundary; existing production IDs and snapshots are retained.

No migration, automatic backfill, unit assumption or stock/production entry creation.
Callers own BEGIN IMMEDIATE. Savepoints also protect callers that catch errors.
"""
from contextlib import contextmanager
import json
import time

from . import production_inventory as inventory, production_items as items
from . import production_catalog
from .production_workflow_models import clean_text


@contextmanager
def atomic(c):
    inventory.require_transaction(c)
    c.execute('SAVEPOINT goods_catalog')
    try:
        yield
        c.execute('RELEASE goods_catalog')
    except Exception:
        c.execute('ROLLBACK TO goods_catalog')
        c.execute('RELEASE goods_catalog')
        raise


def linked_article(c, item_id):
    # Guard existing links even if the workflow flag is off or its schema version
    # is not ready. An unavailable editor must not allow independent item edits.
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_articles'").fetchone():
        return None
    row = c.execute('SELECT * FROM workflow_articles WHERE production_item_id=?', (item_id,)).fetchone()
    return dict(row) if row else None


def legacy_item(c, item_id, expected_updated):
    row = c.execute('SELECT * FROM production_items WHERE id=?', (item_id,)).fetchone()
    if not row or row['deleted_at'] is not None or expected_updated is None or row['updated'] != expected_updated:
        raise ValueError('Item produksi berubah atau sudah dihapus. Muat ulang Daftar barang.')
    return dict(row)


def catalog(c):
    """Read-only projection; no guessed codes, name matches, units or opening balances."""
    goods = inventory.articles(c)
    old = {r['id']: r for r in items.catalog(c, include_deleted=True)}
    linked = {r['production_item_id'] for r in goods if r['production_item_id'] is not None}
    rows = []
    for row in goods:
        item = old.get(row['production_item_id'])
        if item and item['deleted_at'] is not None:
            continue
        rows.append({**row, 'catalog_key': f'article:{row["id"]}',
                     'item_updated': item['updated'] if item else None, 'needs_code': False})
    for item in old.values():
        if item['id'] in linked or item['deleted_at'] is not None:
            continue
        rows.append({'id': None, 'catalog_key': f'item:{item["id"]}', 'code': '', 'name': item['name'],
                     'kind': 'product', 'active': item['active'], 'version': None, 'unit': None,
                     'production_item_id': item['id'], 'item_updated': item['updated'], 'needs_code': True})
    return rows


def audit_item(c, before, after, actor):
    c.execute('''INSERT INTO production_catalog_audit(kind,entity_id,actor,before_value,after_value,created)
                 VALUES ('items',?,?,?,?,?)''',
              (after['id'], actor, json.dumps(before), json.dumps(after), time.time()))


def save(c, code, name, kind, actor, article_id=None, expected_version=None, active=True,
         production_item_id=None, expected_item_updated=None, unit=None):
    with atomic(c):
        prior = inventory.article(c, article_id) if article_id is not None else None
        if prior and prior['version'] != expected_version:
            raise ValueError('Barang berubah. Muat ulang Daftar barang.')
        existing_link = prior['production_item_id'] if prior else None
        if existing_link is not None and production_item_id not in (None, existing_link):
            raise ValueError('Hubungan item produksi tidak dapat diganti.')
        item_id = existing_link if existing_link is not None else production_item_id
        if kind != 'product' and (item_id is not None or expected_item_updated is not None):
            raise ValueError('Hanya barang jadi yang menjadi item produksi.')
        before_item = None
        if kind == 'product':
            if item_id is not None:
                before_item = legacy_item(c, item_id, expected_item_updated)
                linked = linked_article(c, item_id)
                if linked and linked['id'] != article_id:
                    raise ValueError('Item produksi sudah terhubung ke barang lain.')
                # Attaching an identity must not silently rename or reactivate it.
                if existing_link is None and (clean_text(name) != before_item['name'] or active != bool(before_item['active'])):
                    raise ValueError('Nama/status harus sama dengan item lama saat menghubungkan. Ubah setelah hubungan tersimpan.')
            elif expected_item_updated is not None:
                raise ValueError('Pilih item produksi yang akan dihubungkan.')
            # The old catalog is the compatibility identity for website and Telegram.
            # Its duplicate-name/limit validations are deliberately retained.
            current_item = items.save_catalog(c, clean_text(name), active, item_id)
            item_id = current_item['id']
            audit_item(c, before_item, current_item, actor)
        current = inventory.save_article(c, code, name, kind, actor, article_id, expected_version, active, unit)
        if kind == 'product' and current['production_item_id'] is None:
            c.execute('UPDATE workflow_articles SET production_item_id=? WHERE id=?', (item_id, current['id']))
            current = inventory.article(c, current['id'])
            # The same logical change has one catalog audit, with the final linked snapshot.
            c.execute('UPDATE workflow_catalog_audit SET after_value=? WHERE id=(SELECT MAX(id) FROM workflow_catalog_audit WHERE article_id=?)',
                      (json.dumps(current), current['id']))
        return {**current, 'item_updated': current_item['updated'] if kind == 'product' else None}


def delete(c, article_id, expected_version, expected_item_updated, actor):
    with atomic(c):
        prior = inventory.article(c, article_id)
        if prior['version'] != expected_version:
            raise ValueError('Barang berubah. Muat ulang Daftar barang.')
        if prior['kind'] != 'product' or prior['production_item_id'] is None:
            raise ValueError('Gunakan status Nonaktif untuk bahan, afal, atau barang yang belum terhubung.')
        remaining = inventory.balance(c, prior)
        if remaining:
            raise ValueError(f'Barang masih memiliki stok {format(remaining.normalize(), "f")} {prior["unit"]}. '
                             'Kirim atau sesuaikan stoknya menjadi 0 sebelum menghapus.')
        item = legacy_item(c, prior['production_item_id'], expected_item_updated)
        production_catalog.delete(c, 'items', item['id'], item['updated'], actor)
        inventory.save_article(c, prior['code'], prior['name'], prior['kind'], actor,
                               prior['id'], prior['version'], False)
        return {'ok': True, 'id': article_id}
