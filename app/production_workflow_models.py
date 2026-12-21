"""Strict immutable website contracts. No unit default or historical loader."""
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from .production_quantities import canonical

Identity = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]


def clean_text(value: str) -> str:
    if any(unicodedata.category(char).startswith('C') for char in value):
        raise ValueError('Teks harus satu baris tanpa karakter tersembunyi.')
    return value.strip()


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)


class WorkflowLine(FrozenModel):
    article_id: Identity
    role: Literal['material', 'additional', 'output', 'afal']
    quantity: str | None = None
    unit: str | None = Field(None, min_length=1, max_length=40)

    @field_validator('unit')
    @classmethod
    def validate_unit(cls, value):
        if value is not None and (not clean_text(value) or value != clean_text(value)):
            raise ValueError('Satuan tidak valid.')
        return value

    @field_validator('quantity')
    @classmethod
    def validate_quantity(cls, value):
        return canonical(value) if value is not None else None

    @model_validator(mode='after')
    def measurement(self):
        if self.quantity is None and self.role != 'afal':
            raise ValueError('Jumlah wajib diisi; hanya afal boleh belum diketahui.')
        if self.quantity == '0' and self.role in ('material', 'additional'):
            raise ValueError('Jumlah bahan harus positif.')
        return self


class DocumentInput(FrozenModel):
    kind: Literal['receipt', 'production', 'shipment']
    day: date
    reference: str = Field('', max_length=80)
    customer: str = Field('', max_length=120)
    notes: str = Field('', max_length=500)
    operator_id: Identity | None = None
    schedule_id: Identity | None = None
    shift_number: int | None = Field(None, strict=True, ge=1, le=3)
    lines: tuple[WorkflowLine, ...] = Field(min_length=1, max_length=20)
    afal_kg: str | None = None
    source_entry_id: Identity | None = None
    source_entry_version: Identity | None = None

    @field_validator('afal_kg')
    @classmethod
    def manual_afal(cls, value):
        return canonical(value) if value is not None else None

    @field_validator('reference', 'customer', 'notes')
    @classmethod
    def text(cls, value):
        return clean_text(value)

    @model_validator(mode='after')
    def structure(self):
        if (self.source_entry_id is None) != (self.source_entry_version is None):
            raise ValueError('ID dan versi laporan sumber harus diisi bersama.')
        if self.source_entry_id is not None and self.kind != 'production':
            raise ValueError('Laporan sumber hanya untuk produksi.')
        ids = tuple(line.article_id for line in self.lines)
        roles = frozenset(line.role for line in self.lines)
        if len(set(ids)) != len(ids):
            raise ValueError('Gabungkan barang yang sama dalam satu baris.')
        if self.kind == 'receipt' and roles != {'material'}:
            raise ValueError('Penerimaan hanya berisi bahan baku.')
        if self.kind == 'shipment' and roles != {'output'}:
            raise ValueError('Barang keluar hanya berisi barang jadi.')
        if self.afal_kg is not None and (self.kind != 'production' or 'afal' in roles):
            raise ValueError('Afal manual hanya untuk produksi; jangan gabungkan dengan baris stok afal.')
        if self.kind != 'shipment' and self.customer:
            raise ValueError('Pelanggan hanya untuk pengiriman.')
        if self.kind == 'production' and 'output' not in roles:
            raise ValueError('Produksi memerlukan hasil produksi.')
        if self.kind != 'production' and any((self.operator_id, self.schedule_id, self.shift_number)):
            raise ValueError('Shift/operator hanya untuk produksi.')
        if self.kind == 'shipment' and any(line.quantity is None or Decimal(line.quantity) <= 0 for line in self.lines):
            raise ValueError('Jumlah pengiriman harus positif.')
        return self
