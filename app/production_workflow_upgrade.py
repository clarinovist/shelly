"""Explicit workflow storage rebuilds: upgrade v1 -> v2 and the guarded downgrade v2 -> v1.

v2 adds the 'adjustment' document kind. Never imported by startup. Only the approved
migration/downgrade scripts or a disposable test harness may call these, with a verified
backup, on a connection that is not inside a transaction. Both directions use SQLite's
documented rebuild procedure for a changed CHECK through one shared step list.
"""
from collections import namedtuple
from functools import partial

from . import production_workflow_schema as schema

REPLACEMENT = 'workflow_documents_new'
ADJUSTMENT_KIND = 'adjustment'
Target = namedtuple('Target', 'version kinds guard')


def require_idle(c):
    if c.in_transaction:
        raise ValueError('Migrasi harus dimulai di luar transaksi.')


def current_version(c):
    version = schema.stored_version(c)
    if version not in schema.SUPPORTED_VERSIONS:
        raise ValueError('Versi penyimpanan workflow tidak dikenali atau tabel tidak lengkap; migrasi ditolak.')
    return version


def check_document_columns(c):
    columns = tuple(row[1] for row in c.execute('PRAGMA table_info(workflow_documents)'))
    if columns != schema.DOCUMENT_COLUMNS:
        raise ValueError('Kolom workflow_documents tidak sesuai skema workflow; migrasi ditolak.')
    if c.execute('SELECT 1 FROM sqlite_master WHERE name=?', (REPLACEMENT,)).fetchone():
        raise ValueError(f'Tabel sisa {REPLACEMENT} ditemukan; periksa manual sebelum migrasi.')


def refuse_adjustments(c):
    count = c.execute('SELECT COUNT(*) FROM workflow_documents WHERE kind=?', (ADJUSTMENT_KIND,)).fetchone()[0]
    if count:
        raise ValueError(f'Downgrade ditolak: ada {count} dokumen penyesuaian stok ({ADJUSTMENT_KIND}); '
                         'kode lama tidak bisa membaca dokumen itu.')


def allow_everything(c):
    """Upgrade guard: v2 accepts every v1 row."""


def copy_documents(c, kinds):
    c.execute(schema.documents_sql(REPLACEMENT, kinds=kinds))
    columns = ','.join(schema.DOCUMENT_COLUMNS)
    c.execute(f'INSERT INTO {REPLACEMENT}({columns}) SELECT {columns} FROM workflow_documents')


def swap_documents(c):
    # Foreign keys are OFF: the child tables keep naming workflow_documents and match the renamed table.
    c.execute('DROP TABLE workflow_documents')
    c.execute(f'ALTER TABLE {REPLACEMENT} RENAME TO workflow_documents')


def restore_index(c):
    c.execute(schema.DOCUMENT_INDEX)


def stamp_version(c, version):
    c.execute('UPDATE workflow_meta SET version=? WHERE id=1', (version,))


def verify_integrity(c):
    if c.execute('PRAGMA foreign_key_check').fetchall():
        raise ValueError('Pemeriksaan foreign key gagal setelah migrasi; dibatalkan.')


def rebuild(c, target):
    """Runs inside the caller's BEGIN IMMEDIATE; returns False when storage is already at the target."""
    if current_version(c) == target.version:
        return False
    check_document_columns(c)
    target.guard(c)
    steps = (partial(copy_documents, kinds=target.kinds), swap_documents, restore_index,
             partial(stamp_version, version=target.version), verify_integrity)
    for step in steps:
        step(c)
    return True


def disable_foreign_keys(c):
    c.execute('PRAGMA foreign_keys=OFF')
    if c.execute('PRAGMA foreign_keys').fetchone()[0] != 0:
        raise ValueError('Foreign key tidak dapat dimatikan untuk migrasi; dibatalkan.')


def migrate(c, target):
    require_idle(c)
    if current_version(c) == target.version:
        return False
    disable_foreign_keys(c)
    try:
        c.execute('BEGIN IMMEDIATE')
        changed = rebuild(c, target)
        c.execute('COMMIT')
        return changed
    except Exception:
        if c.in_transaction:
            c.execute('ROLLBACK')
        raise
    finally:
        c.execute('PRAGMA foreign_keys=ON')


V2 = Target(schema.VERSION, schema.DOCUMENT_KINDS, allow_everything)
V1 = Target(schema.LEGACY_VERSION, schema.LEGACY_DOCUMENT_KINDS, refuse_adjustments)


def upgrade_to_v2(c):
    """Idempotent. True when it migrated, False when storage was already v2."""
    return migrate(c, V2)


def downgrade_to_v1(c):
    """Idempotent rollback aid. Refuses (ValueError, nothing changed) while any adjustment document exists."""
    return migrate(c, V1)
