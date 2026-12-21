"""Draft contracts have no implicit unit, stock, tenant or ERP fields."""
import importlib

import pytest
from pydantic import ValidationError


def draft(kind='receipt', **changes):
    return {'kind': kind, 'day': '2026-09-19', 'lines': [{'article_id': 1, 'role': 'material', 'quantity': '12,25'}], **changes}


def model():
    return importlib.import_module('app.production_workflow_models').DocumentInput


def test_draft_keeps_quantity_separate_from_kg():
    value = model().model_validate(draft())
    assert value.lines[0].quantity == '12.25'
    assert not hasattr(value.lines[0], 'kg')
    with pytest.raises(ValidationError):
        value.kind = 'shipment'


def test_customer_shipment_requires_customer_and_output_lines():
    with pytest.raises(ValidationError):
        model().model_validate(draft('shipment'))
    value = model().model_validate(draft('shipment', customer='Pelanggan uji', lines=[{'article_id': 2, 'role': 'output', 'quantity': '4'}]))
    assert value.customer == 'Pelanggan uji'


def test_production_allows_unknown_afal_but_not_unknown_result():
    value = draft('production', lines=[{'article_id': 1, 'role': 'material', 'quantity': '100'}, {'article_id': 2, 'role': 'output', 'quantity': '90'}, {'article_id': 3, 'role': 'afal', 'quantity': None}])
    assert model().model_validate(value).lines[-1].quantity is None
    value['lines'][1]['quantity'] = None
    with pytest.raises(ValidationError):
        model().model_validate(value)


@pytest.mark.parametrize('change', [
    {'tenant': 'invalid'}, {'customer': 'not a shipment'}, {'day': 'bad'}, {'notes': 'bad\x00text'},
    {'lines': []}, {'lines': [{'article_id': True, 'role': 'material', 'quantity': '1'}]},
    {'lines': [{'article_id': 1, 'role': 'material', 'quantity': '0'}]},
    {'lines': [{'article_id': 1, 'role': 'output', 'quantity': '1'}]},
    {'lines': [{'article_id': 1, 'role': 'material', 'quantity': '1'}] * 2},
])
def test_invalid_draft_contracts(change):
    with pytest.raises(ValidationError):
        model().model_validate(draft(**change))
