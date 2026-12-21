"""Exact quantities; a missing unit/measurement is never kilograms or zero."""
import re
from dataclasses import dataclass
from decimal import Decimal

MAX_QUANTITY = Decimal('1000000')
MAX_GRAMS = 1_000_000_000


def canonical(value: str) -> str:
    """One dot OR comma is always decimal, never a thousands separator."""
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,7}(?:[.,][0-9]{1,6})?', value):
        raise ValueError('Jumlah 0–1.000.000, maksimal 6 desimal; tanpa pemisah ribuan.')
    amount = Decimal(value.replace(',', '.'))
    if amount > MAX_QUANTITY:
        raise ValueError('Jumlah melebihi 1.000.000 per baris.')
    return format(amount.normalize(), 'f')


@dataclass(frozen=True)
class Quantity:
    amount: Decimal | None
    unit: str | None

    def __post_init__(self):
        if self.amount is not None and (not isinstance(self.amount, Decimal) or not self.amount.is_finite() or self.amount < 0):
            raise ValueError('Jumlah tidak valid.')
        if self.unit is not None and (not isinstance(self.unit, str) or not self.unit.strip()):
            raise ValueError('Satuan tidak valid.')

    def grams(self, factor: Decimal | None) -> int:
        if self.amount is None or not self.unit or factor is None:
            raise ValueError('Satuan massa dan konversi belum direkonsiliasi.')
        if not isinstance(factor, Decimal) or not factor.is_finite() or factor <= 0:
            raise ValueError('Konversi massa tidak valid.')
        result = self.amount * factor
        if result != result.to_integral_value() or result > MAX_GRAMS:
            raise ValueError('Hasil konversi harus gram bulat dalam batas laporan.')
        return int(result)

    def plus(self, other: 'Quantity') -> 'Quantity':
        if not self.unit or self.unit != other.unit or self.amount is None or other.amount is None:
            raise ValueError('Jumlah hanya dapat dijumlahkan dalam satuan yang sama dan diketahui.')
        return Quantity(self.amount + other.amount, self.unit)
