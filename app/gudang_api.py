"""Warehouse-app API (own cookie/role). Reuses the workflow connection gate and rate limiter."""
from decimal import Decimal
from typing import ClassVar, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import Field, field_validator, model_validator

from . import gudang, security, production_inventory as inventory, production_workflow_posting as posting
from . import production_workflow_schema as schema
from .production_quantities import canonical
from .production_workflow_api import connection, rate
from .production_workflow_models import FrozenModel, Identity, clean_text

router = APIRouter(prefix='/shelly/api/gudang')
KEY_PATTERN = r'^gudang:[A-Za-z0-9:_-]{12,153}$'


def reader(user=Depends(security.gudang_session)):
    return rate(user)


def writer(user=Depends(security.gudang_session)):
    return rate(user, True)


class StockLine(FrozenModel):
    article_id: Identity
    quantity: str
    not_positive: ClassVar[str]

    @field_validator('quantity')
    @classmethod
    def positive(cls, value):
        value = canonical(value)
        if Decimal(value) <= 0:
            raise ValueError(cls.not_positive)
        return value


class ShipmentLine(StockLine):
    not_positive = 'Jumlah pengiriman harus positif.'


class ReceiptLine(StockLine):
    not_positive = 'Jumlah barang masuk harus positif.'


class StockDocumentInput(FrozenModel):
    request_key: str = Field(pattern=KEY_PATTERN)
    reference: str = Field('', max_length=80)
    notes: str = Field('', max_length=500)

    @field_validator('reference', 'notes')
    @classmethod
    def single_line(cls, value):
        return clean_text(value)

    @model_validator(mode='after')
    def distinct_articles(self):
        ids = tuple(line.article_id for line in self.lines)
        if len(set(ids)) != len(ids):
            raise ValueError('Gabungkan barang yang sama dalam satu baris.')
        return self


class ShipmentInput(StockDocumentInput):
    lines: tuple[ShipmentLine, ...] = Field(min_length=1, max_length=20)
    customer: str = Field('', max_length=120)

    @field_validator('customer')
    @classmethod
    def single_line_customer(cls, value):
        return clean_text(value)


class ReceiptInput(StockDocumentInput):
    lines: tuple[ReceiptLine, ...] = Field(min_length=1, max_length=20)


class AdjustmentInput(FrozenModel):
    request_key: str = Field(pattern=KEY_PATTERN)
    article_id: Identity
    expected_version: Identity
    expected_balance: str = Field(pattern=gudang.BALANCE_PATTERN)
    counted: str
    reason: str = Field(min_length=5, max_length=500)

    @field_validator('counted')
    @classmethod
    def counted_quantity(cls, value):
        return canonical(value)


@router.get('/state')
def state(user=Depends(reader)):
    with connection() as c:
        day = gudang.today(gudang.clock())
        return {'username': user['username'], 'posting_enabled': posting.gudang_posting_enabled(),
                'adjustments_ready': schema.adjustments_ready(c), 'today': day,
                'articles': gudang.stock_view(c, day)}


@router.get('/stock/{identity}/movements')
def movements(identity: int = Path(ge=1, le=2**63-1), limit: int = Query(25, ge=1, le=100),
              offset: int = Query(0, ge=0, le=100000), user=Depends(reader)):
    with connection() as c:
        return inventory.movement_history(c, identity, limit, offset)


@router.post('/shipments')
def create_shipment(body: ShipmentInput, user=Depends(writer)):
    with connection(True) as c:
        lines = [{'article_id': line.article_id, 'quantity': line.quantity} for line in body.lines]
        return gudang.ship(c, user['username'], body.request_key, lines, body.customer, body.reference,
                           body.notes, gudang.clock())


@router.post('/receipts')
def create_receipt(body: ReceiptInput, user=Depends(writer)):
    with connection(True) as c:
        lines = [{'article_id': line.article_id, 'quantity': line.quantity} for line in body.lines]
        return gudang.receive(c, user['username'], body.request_key, lines, body.reference, body.notes, gudang.clock())


@router.post('/adjustments')
def create_adjustment(body: AdjustmentInput, user=Depends(writer)):
    with connection(True) as c:
        gudang.require_ledger_open()
        if not schema.adjustments_ready(c):
            raise HTTPException(503, gudang.NOT_PREPARED)
        return gudang.adjust(c, user['username'], body.request_key, body.article_id, body.expected_version,
                             body.expected_balance, body.counted, body.reason, gudang.clock())


@router.get('/recent')
def recent(limit: int = Query(5, ge=1, le=10), user=Depends(reader)):
    with connection() as c:
        return {'rows': gudang.history(c, None, limit, 0)['rows']}


@router.get('/history')
def history(limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
            kind: Literal['receipt', 'shipment', 'adjustment'] | None = None, user=Depends(reader)):
    with connection() as c:
        return gudang.history(c, kind, limit, offset)
