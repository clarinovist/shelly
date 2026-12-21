"""Atomic finalization and reversal. Disabled until separately activated."""
import os
from contextlib import contextmanager
from datetime import datetime

from .energy import TZ
from . import production_inventory as inventory, production_workflow_store as store


GUDANG_PREFIX = 'gudang:'


def posting_enabled():
    return os.environ.get('SHELLY_WORKFLOW_POSTING') == 'true'


def gudang_posting_enabled():
    return os.environ.get('SHELLY_GUDANG_POSTING') == 'true'


def is_gudang_document(document):
    return document['reported_by'].startswith(GUDANG_PREFIX)


@contextmanager
def atomic(c):
    inventory.require_transaction(c)
    c.execute('SAVEPOINT workflow_operation')
    try:
        yield
        c.execute('RELEASE workflow_operation')
    except Exception:
        c.execute('ROLLBACK TO workflow_operation')
        c.execute('RELEASE workflow_operation')
        raise


def require_posting():
    if not posting_enabled():
        raise ValueError('Pembukuan stok belum diaktifkan; simpan sebagai draf.')


def require_reversal_allowed(document):
    """Warehouse-app documents never depend on SHELLY_WORKFLOW_POSTING.

    Admin reversal stays possible after SHELLY_GUDANG_POSTING is switched off, so the
    flag can act as an emergency stop without stranding a wrong shipment or adjustment.
    """
    if is_gudang_document(document):
        return
    require_posting()


def finalize(c, identity, actor, version):
    require_posting()
    with atomic(c):
        current = store.checked(c, identity, version)
        if current['day'] > datetime.now(TZ).date().isoformat():
            raise ValueError('Dokumen masa depan belum dapat dibukukan.')
        if current['payload'].get('source_entry_id') is not None:
            from .production_openings import ready
            if not ready(c):
                raise ValueError('Saldo awal bertanggal belum disiapkan; laporan Telegram tidak dibukukan otomatis.')
        movements = inventory.movement_plan(c, current)
        linked = None
        if current['kind'] == 'production':
            from .production_batches import link_output
            linked = link_output(c, current, actor)
        inventory.post_movements(c, identity, movements)
        return store.transition(c, current, 'posted', actor, 'Dokumen dibukukan', linked)


def cancel(c, identity, actor, version, reason):
    with atomic(c):
        current = store.checked(c, identity, version, ('draft', 'posted'))
        reason = store.reason_text(reason)
        if current['status'] == 'posted':
            require_reversal_allowed(current)
            inventory.reverse(c, identity)
            if current['linked_entry_id'] is not None and current['payload'].get('source_entry_id') is None:
                from .production_batches import cancel_output
                cancel_output(c, current, actor, reason)
        return store.transition(c, current, 'cancelled', actor, reason)
