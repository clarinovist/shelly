"""Bridge only explicitly reconciled mass outputs to existing shift records."""
from decimal import Decimal

from . import production_entries as entries, production_shifts as shifts
from . import production_inventory as inventory
from .production_quantities import Quantity, MAX_GRAMS


def link_output(c, document, actor):
    payload = document['payload']
    if payload.get('source_entry_id') is not None:
        from .production_inventory_sources import validate
        from .production_workflow_models import DocumentInput
        fields = {k: payload[k] for k in DocumentInput.model_fields if k in payload}
        fields['lines'] = [{k: line[k] for k in ('article_id','role','quantity','unit')} for line in payload['lines']]
        validate(c, DocumentInput.model_validate(fields), document['id'])
        # Source additions may now exist before shift end; posting must still wait.
        shifts.resolve(c, payload['day'], payload['shift_number'], payload['schedule_id'])
        return payload['source_entry_id']
    if not all(payload.get(k) for k in ('operator_id', 'schedule_id', 'shift_number')):
        raise ValueError('Pilih operator dan shift terkonfigurasi sebelum membukukan produksi.')
    period = shifts.resolve(c, payload['day'], payload['shift_number'], payload['schedule_id'])
    entries.worker(c, payload['operator_id'])
    outputs = tuple((line, inventory.article(c, line['article_id'])) for line in payload['lines'] if line['role'] == 'output')
    # Non-mass/unmapped outputs are explicit unlinked production, never inferred kg.
    if any(item['grams_per_unit'] is None or item['production_item_id'] is None for _, item in outputs):
        return None
    values = tuple({'item_id': item['production_item_id'], 'grams': Quantity(Decimal(line['quantity']), item['unit']).grams(Decimal(item['grams_per_unit']))}
                   for line, item in outputs)
    total = sum(line['grams'] for line in values)
    if total > MAX_GRAMS:
        raise ValueError('Total konversi massa melebihi batas laporan.')
    key = f'workflow-document-{document["id"]}'
    if c.execute('SELECT 1 FROM production_shift_entries WHERE reported_by=? AND request_key=?', (document['reported_by'], key)).fetchone():
        raise ValueError('Referensi output sudah digunakan; periksa riwayat sebelum membukukan.')
    result = entries.create(c, period, total, document['reported_by'], 'web', key,
                            operator_id=payload['operator_id'], items=list(values), reason=payload['notes'],
                            stock_auto=False)
    return result['id']


def guard_linked_edit(c, entry_id, workflow_document_id=None, *, allow_automatic_stock=False):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_documents'").fetchone():
        return
    linked = c.execute("SELECT id,status,request_key,json_extract(payload,'$.source_entry_id') AS source_entry_id FROM workflow_documents WHERE linked_entry_id=?", (entry_id,)).fetchone()
    if linked and linked['source_entry_id'] is not None:
        automatic = linked['request_key'].startswith(f'production-stock-entry-{entry_id}-v')
        if linked['status'] == 'posted' and not (allow_automatic_stock and automatic):
            raise entries.Error('Laporan sudah dibukukan ke stok. Batalkan dokumen persediaan dahulu sebelum mengoreksi laporan.')
        return  # A draft may become stale; posting validates the source version again.
    if linked and (linked['id'] != workflow_document_id or linked['status'] != 'posted'):
        raise entries.Error('Input terhubung ke workflow stok; batalkan melalui dokumen workflow, bukan koreksi kg terpisah.')


def cancel_output(c, document, actor, reason):
    prior = entries.get(c, document['linked_entry_id'])
    return entries.revise(c, prior['id'], None, actor, prior['version'], reason, cancel=True,
                          workflow_document_id=document['id'])
