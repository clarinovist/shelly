"""Audited removal of production masters; reports retain their foreign keys."""
import json
import math
import time

from .production import ProductionError


def delete(c, kind, entity_id, expected_updated, actor):
    """Caller owns BEGIN IMMEDIATE; tombstone and audit commit together."""
    if kind not in ('workers', 'items'):
        raise ProductionError('Jenis daftar tidak valid.')
    if type(entity_id) is not int or not 1 <= entity_id <= 2**63 - 1:
        raise ProductionError('ID tidak valid.')
    if type(expected_updated) not in (int, float) or not math.isfinite(expected_updated) or expected_updated < 0:
        raise ProductionError('Versi daftar tidak valid.')
    # Table comes only from the fixed allowlist above, never a supplied SQL name.
    table = 'production_' + kind
    row = c.execute(f'SELECT * FROM {table} WHERE id=?', (entity_id,)).fetchone()
    if not row or row['deleted_at'] is not None or row['updated'] != expected_updated:
        raise ProductionError('Data berubah, sudah dihapus, atau tidak ditemukan. Muat ulang daftar sebelum menghapus.')
    now = time.time()
    c.execute(f'UPDATE {table} SET active=0,deleted_at=?,updated=? WHERE id=?', (now, now, entity_id))
    after = dict(c.execute(f'SELECT * FROM {table} WHERE id=?', (entity_id,)).fetchone())
    c.execute('''INSERT INTO production_catalog_audit(kind,entity_id,actor,before_value,after_value,created)
                 VALUES (?,?,?,?,?,?)''', (kind, entity_id, actor, json.dumps(dict(row)), json.dumps(after), now))
    return {'ok': True, 'id': entity_id}
