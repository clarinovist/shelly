"""Opt-in workflow API, explicit source links and dated opening stock; no installer/import."""
import csv
import io
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import Response
from pydantic import Field

from . import db, security, production_inventory as inventory, production_workflow_schema as schema
from . import production_workflow_store as store, production_workflow_posting as posting, production_goods as goods
from .production_workflow_models import DocumentInput, FrozenModel, Identity
from . import production_inventory_sources as sources, production_openings as openings

router = APIRouter(prefix='/shelly/api/production/workflow')
READ_LIMIT, WRITE_LIMIT = 180, 40
limiter = {}
_lock = threading.Lock()


def rate(user, write=False):
    global limiter
    now = time.monotonic()
    key = (user['token_hash'], write)
    with _lock:
        fresh = {k: tuple(t for t in times if t > now - 60) for k, times in limiter.items() if times and times[-1] > now - 60}
        times = fresh.get(key, ())
        if len(times) >= (WRITE_LIMIT if write else READ_LIMIT) or (key not in fresh and len(fresh) >= 1024):
            raise HTTPException(429, 'Terlalu banyak permintaan workflow. Tunggu satu menit.')
        limiter = {**fresh, key: (*times, now)}
    return user


def reader(user=Depends(security.session)):
    return rate(user)


def inventory_admin(user=Depends(security.admin)):
    return rate(user, True)


def writer(user=Depends(security.operations_writer)):
    return rate(user, True)


def enabled():
    return os.environ.get('SHELLY_WORKFLOW_ENABLED') == 'true'


@contextmanager
def connection(write=False):
    if not enabled():
        raise HTTPException(503, 'Workflow belum diaktifkan; tidak ada data yang disimpan.')
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            if not schema.ready(c):
                raise HTTPException(503, 'Penyimpanan workflow belum disiapkan melalui migrasi yang disetujui.')
            yield c
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except sqlite3.Error as exc:
        logging.getLogger(__name__).error('Workflow database failure: %s', type(exc).__name__)
        raise HTTPException(503, 'Penyimpanan workflow tidak tersedia. Coba lagi tanpa membuat input ganda.') from exc


@router.get('/status')
def status(user=Depends(reader)):
    if not enabled():
        return {'enabled': False, 'storage_ready': False, 'posting_enabled': False, 'automatic_production_stock': False, 'summary': None}
    with connection() as c:
        from .production_entries import automatic_stock_enabled
        return {'enabled': True, 'storage_ready': True, 'posting_enabled': posting.posting_enabled(),
                'automatic_production_stock': automatic_stock_enabled(), 'summary': store.summary(c),
                'opening_storage_ready': openings.ready(c)}


class ArticleInput(FrozenModel):
    code: str | None = Field(None, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    kind: Literal['material', 'product', 'afal']
    active: bool = Field(True, strict=True)
    unit: Literal['kg'] | None = None
    id: Identity | None = None
    expected_version: Identity | None = None
    production_item_id: Identity | None = None
    expected_item_updated: float | None = Field(None, strict=True, ge=0, allow_inf_nan=False)


@router.get('/catalog')
def catalog(user=Depends(reader)):
    with connection() as c:
        return goods.catalog(c)


@router.get('/articles')
def articles(user=Depends(reader)):
    with connection() as c:
        return inventory.articles(c)


@router.post('/articles')
def save_article(body: ArticleInput, user=Depends(inventory_admin)):
    with connection(True) as c:
        return goods.save(c, body.code, body.name, body.kind, f'web:{user["username"]}',
                          body.id, body.expected_version, body.active, body.production_item_id, body.expected_item_updated, body.unit)


class OpeningInput(FrozenModel):
    expected_version: Identity
    day: date
    quantity: str = Field(min_length=1, max_length=20)
    reason: str = Field(min_length=5, max_length=500)


@router.put('/articles/{identity}/opening')
def save_opening(body: OpeningInput, identity: int = Path(ge=1, le=2**63-1), user=Depends(inventory_admin)):
    with connection(True) as c:
        return openings.save(c, identity, body.expected_version, body.day.isoformat(), body.quantity, f'web:{user["username"]}', body.reason)


@router.get('/articles/{identity}/opening-history')
def opening_history(identity: int = Path(ge=1, le=2**63-1), limit: int = Query(10, ge=1, le=100),
                    offset: int = Query(0, ge=0, le=100000), user=Depends(reader)):
    with connection() as c:
        return openings.history(c, identity, limit, offset)


@router.get('/sources')
def source_reports(start_day: date | None = None, end_day: date | None = None,
                   shift_number: int | None = Query(None, ge=1, le=3), limit: int = Query(25, ge=1, le=100),
                   offset: int = Query(0, ge=0, le=100000), user=Depends(reader)):
    with connection() as c:
        return sources.listing(c, start_day.isoformat() if start_day else None, end_day.isoformat() if end_day else None, shift_number, limit, offset)


class ArticleDeletion(FrozenModel):
    expected_version: Identity
    expected_item_updated: float = Field(strict=True, ge=0, allow_inf_nan=False)


@router.delete('/articles/{identity}')
def delete_article(body: ArticleDeletion, identity: int = Path(ge=1, le=2**63-1), user=Depends(inventory_admin)):
    with connection(True) as c:
        return goods.delete(c, identity, body.expected_version, body.expected_item_updated, f'web:{user["username"]}')


@router.get('/stock')
def stock(user=Depends(reader)):
    with connection() as c:
        return inventory.balances(c)


@router.get('/stock/{identity}/movements')
def movements(identity: int = Path(ge=1, le=2**63-1), limit: int = Query(25, ge=1, le=100),
              offset: int = Query(0, ge=0, le=100000), user=Depends(reader)):
    with connection() as c:
        return inventory.movement_history(c, identity, limit, offset)


class CreateInput(FrozenModel):
    request_key: str = Field(pattern=r'^[A-Za-z0-9:_-]{12,160}$')
    document: DocumentInput


class RevisionInput(FrozenModel):
    expected_version: Identity
    reason: str = Field(min_length=5, max_length=500)
    document: DocumentInput


class VersionInput(FrozenModel):
    expected_version: Identity


class CancellationInput(VersionInput):
    reason: str = Field(min_length=5, max_length=500)


@router.post('/documents')
def create_document(body: CreateInput, user=Depends(writer)):
    with connection(True) as c:
        return store.create(c, body.document, f'web:{user["username"]}', body.request_key)


@router.put('/documents/{identity}')
def revise_document(body: RevisionInput, identity: int = Path(ge=1, le=2**63-1), user=Depends(writer)):
    with connection(True) as c:
        return store.revise(c, identity, body.document, f'web:{user["username"]}', body.expected_version, body.reason)


@router.post('/documents/{identity}/post')
def post_document(body: VersionInput, identity: int = Path(ge=1, le=2**63-1), user=Depends(inventory_admin)):
    with connection(True) as c:
        return posting.finalize(c, identity, f'web:{user["username"]}', body.expected_version)


@router.post('/documents/{identity}/cancel')
def cancel_document(body: CancellationInput, identity: int = Path(ge=1, le=2**63-1), user=Depends(writer)):
    with connection(True) as c:
        if user['role'] != 'admin' and store.get(c, identity)['status'] != 'draft':
            raise HTTPException(403, 'Hanya admin yang dapat membatalkan transaksi yang sudah dibukukan.')
        return posting.cancel(c, identity, f'web:{user["username"]}', body.expected_version, body.reason)


@router.get('/documents/{identity}')
def document(identity: int = Path(ge=1, le=2**63-1), user=Depends(reader)):
    with connection() as c:
        return store.get(c, identity)


@router.get('/documents/{identity}/audit')
def audit(identity: int = Path(ge=1, le=2**63-1), limit: int = Query(10, ge=1, le=100),
          offset: int = Query(0, ge=0, le=100000), user=Depends(reader)):
    with connection() as c:
        rows = store.audit(c, identity, limit, offset)
        total = c.execute('SELECT COUNT(*) FROM workflow_audit WHERE document_id=?', (identity,)).fetchone()[0]
        return {'rows': rows, 'total': total, 'limit': limit, 'offset': offset}


def filters(kind: Literal['receipt', 'production', 'shipment', 'adjustment', 'stock'] | None = None,
            status: Literal['draft', 'posted', 'cancelled'] | None = None,
            start_day: date | None = None, end_day: date | None = None,
            shift_number: int | None = Query(None, ge=1, le=3), product_id: int | None = Query(None, ge=1, le=2**63-1)):
    return {'kind': kind, 'status': status, 'start_day': start_day.isoformat() if start_day else None,
            'end_day': end_day.isoformat() if end_day else None, 'shift_number': shift_number, 'product_id': product_id}


@router.get('/documents')
def documents(filters=Depends(filters), limit: int = Query(25, ge=1, le=100),
              offset: int = Query(0, ge=0, le=100000), user=Depends(reader)):
    with connection() as c:
        return store.listing(c, **filters, limit=limit, offset=offset)


@router.get('/recap')
def recap(filters=Depends(filters), limit: int = Query(25, ge=1, le=100),
          offset: int = Query(0, ge=0, le=100000), user=Depends(reader)):
    from .production_workflow_recap import recap as read_recap
    if filters['kind'] not in (None, 'production'):
        raise HTTPException(422, 'Rekap hanya untuk produksi.')
    with connection() as c:
        return read_recap(c, **{k: v for k, v in filters.items() if k != 'kind'}, limit=limit, offset=offset)


NUMBER = re.compile(r'-?[0-9]+(?:\.[0-9]+)?')


QUANTITY_COLUMN = 9


def csv_quantity(value):
    """Signed ledger quantities (adjustments) stay numeric; every other cell is formula-guarded."""
    return value if isinstance(value, str) and NUMBER.fullmatch(value) else csv_cell(value)


def csv_cell(value):
    text = str(value) if value is not None else ''
    return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) or text.startswith(('\t', '\r', '\n')) else text


@router.get('/export')
def export(filters=Depends(filters), user=Depends(reader)):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['dokumen', 'tanggal_WIB', 'jenis', 'status', 'referensi', 'pelanggan', 'kode', 'barang', 'peran', 'jumlah', 'satuan', 'pelapor_awal', 'versi', 'output_terhubung', 'shift', 'afal_manual_kg', 'laporan_sumber', 'versi_sumber'])
    with connection() as c:
        offset = 0
        while True:
            data = store.listing(c, **filters, limit=100, offset=offset)
            for row in data['rows']:
                for index, line in enumerate(row['payload']['lines']):
                    quantity = line['quantity'] if line['quantity'] is not None else 'belum diukur'
                    cells = [row['id'], row['day'], row['kind'], row['status'], row['payload']['reference'], row['payload']['customer'],
                        line['code'], line['name'], line['role'], quantity,
                        line['unit'] or 'belum direkonsiliasi', row['reported_by'], row['version'], row['linked_entry_id'], row['payload'].get('shift_number'),
                        row['payload'].get('afal_kg') if index == 0 else None, row['payload'].get('source_entry_id'), row['payload'].get('source_entry_version')]
                    writer.writerow([csv_quantity(v) if position == QUANTITY_COLUMN else csv_cell(v) for position, v in enumerate(cells)])
            offset += 100
            if offset >= data['total']:
                break
    return Response('\ufeff' + out.getvalue(), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="workflow-produksi.csv"'})
