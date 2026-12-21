"""Exact, unit-aware amounts must never invent kg or measured afal."""
import importlib
from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest


def module():
    return importlib.import_module('app.production_quantities')


@pytest.mark.parametrize(('text', 'expected'), [('0', '0'), ('1,25', '1.25'), ('1.250000', '1.25'), ('1000000', '1000000'), ('0.000001', '0.000001')])
def test_exact_canonical_decimal(text, expected):
    assert module().canonical(text) == expected


@pytest.mark.parametrize('text', [True, 1, 1.2, '', ' ', '-1', '+1', '1e3', 'NaN', 'Infinity', '1.000,25', '1,000,000', '1 000', '0.0000001', '1000001'])
def test_invalid_quantities_fail_closed(text):
    with pytest.raises(ValueError):
        module().canonical(text)


def test_unknown_is_not_zero_and_cannot_convert_to_mass():
    q = module().Quantity(None, None)
    assert q.amount is None
    with pytest.raises(ValueError):
        q.grams(None)
    with pytest.raises(ValueError):
        module().Quantity(Decimal('2'), None).grams(Decimal('1000'))


def test_explicit_conversion_is_exact_and_immutable():
    q = module().Quantity(Decimal('1.25'), 'kg')
    assert q.grams(Decimal('1000')) == 1250
    with pytest.raises(FrozenInstanceError):
        q.unit = 'g'
    with pytest.raises(ValueError):
        q.grams(None)
    with pytest.raises(ValueError):
        module().Quantity(Decimal('0.000001'), 'kg').grams(Decimal('1000'))


def test_units_do_not_cross_add():
    q = module().Quantity(Decimal('1'), 'kg')
    assert q.plus(module().Quantity(Decimal('0.2'), 'kg')).amount == Decimal('1.2')
    assert q.amount == Decimal('1')
    for other in [module().Quantity(Decimal('1'), 'pcs'), module().Quantity(None, 'kg')]:
        with pytest.raises(ValueError):
            q.plus(other)
