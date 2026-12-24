"""Read-only production source selection and explicit versioned one-to-one linkage."""
from decimal import Decimal

from . import production_entries as entries


def source(c, identity):
    if type(identity) is not int or not 1 <= identity <= 2**63 - 1:
        raise ValueError('ID laporan sumber tidak valid.')
    try:
        row = entries.get(c, identity)
    except entries.Error as exc:
        raise ValueError(str(exc)) from exc
    return row


def _outputs(row, articles):
    if row['status'] != 'active':
        raise ValueError('Laporan sumber sudah dibatalkan.')
    if not row['items'] or sum(i['grams'] for i in row['items']) != row['grams']:
        raise ValueError('Rincian produk sumber belum lengkap; koreksi laporan terlebih dahulu.')
    if len(row['items']) > entries.items.MAX_LINES:
        raise ValueError('Terlalu banyak produk untuk satu dokumen (maksimal 20 baris termasuk bahan). Perlu penanganan terpisah tanpa memecah hasil otomatis.')
    result = []
    for item in row['items']:
        article = articles.get(item['item_id'])
        if not article or not article['active'] or article['kind'] != 'product' or article['unit'] != 'kg' or article['grams_per_unit'] != '1000':
            raise ValueError('Lengkapi kode, status aktif dan satuan kg produk sumber di Barang Jadi.')
        result.append({'article_id': article['id'], 'role': 'output', 'quantity': format(Decimal(item['grams']) / 1000, 'f'),
                       'unit': 'kg', 'name': article['name'], 'code': article['code']})
    return result


def outputs(c, row):
    item_ids = [item['item_id'] for item in row['items']]
    articles = {}
    if item_ids:
        marks = ','.join('?' * len(item_ids))
        articles = {r['production_item_id']: dict(r) for r in c.execute(
            f'SELECT * FROM workflow_articles WHERE production_item_id IN ({marks})', item_ids)}
    return _outputs(row, articles)


def validate(c, body, document_id=None):
    row = source(c, body.source_entry_id)
    if row['version'] != body.source_entry_version or row['status'] != 'active':
        raise ValueError('Laporan sumber berubah/dibatalkan; batalkan draf basi lalu pilih ulang laporan.')
    linked = c.execute('SELECT id FROM workflow_documents WHERE linked_entry_id=?', (row['id'],)).fetchone()
    if linked and linked['id'] != document_id:
        raise ValueError('Laporan sudah terhubung ke dokumen persediaan lain.')
    expected = outputs(c, row)
    actual = [line for line in body.lines if line.role == 'output']
    if {line.article_id: (Decimal(line.quantity), line.unit) for line in actual} != {
            line['article_id']: (Decimal(line['quantity']), 'kg') for line in expected}:
        raise ValueError('Produk/jumlah hasil harus sama dengan laporan sumber; koreksi melalui laporan asal.')
    if (body.day.isoformat(), body.operator_id, body.schedule_id, body.shift_number) != (
            row['operational_day'], row['operator_id'], row['schedule_id'], row['shift_number']):
        raise ValueError('Tanggal/operator/shift harus mengikuti laporan sumber.')
    return {'id': row['id'], 'version': row['version'], 'reported_by': row['reported_by'], 'source': row['source'],
            'grams': row['grams'], 'items': row['items'], 'operator_name': row['operator_name']}


def listing(c, start_day=None, end_day=None, shift_number=None, limit=25, offset=0):
    from .production_workflow_store import filter_sql
    filter_sql(start_day=start_day, end_day=end_day, shift_number=shift_number)
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 100000:
        raise ValueError('Halaman laporan tidak valid.')
    clauses = ["source IN ('web','telegram','kiosk')"]
    params = []
    for column, op, value in [('operational_day', '>=', start_day), ('operational_day', '<=', end_day), ('shift_number', '=', shift_number)]:
        if value is not None:
            clauses.append(f'{column}{op}?'); params.append(value)
    where = ' AND '.join(clauses)
    total = c.execute('SELECT COUNT(*) FROM production_shift_entries WHERE ' + where, params).fetchone()[0]
    offset = min(offset, max(0, ((total - 1) // limit) * limit))
    ids = [r[0] for r in c.execute('SELECT id FROM production_shift_entries WHERE ' + where + ' ORDER BY operational_day DESC,id DESC LIMIT ? OFFSET ?', (*params, limit, offset))]
    rows = []
    if ids:
        # Batch per page instead of source/linked/output queries per row.
        marks = ','.join('?' * len(ids))
        entries_by_id = {r['id']: dict(r) for r in c.execute(
            f'SELECT * FROM production_shift_entries WHERE id IN ({marks})', ids)}
        lines_by_entry = {}
        for line in c.execute(f'SELECT entry_id,item_id,item_name,grams FROM production_entry_items '
                              f'WHERE entry_id IN ({marks}) ORDER BY position', ids):
            lines_by_entry.setdefault(line['entry_id'], []).append(
                {'item_id': line['item_id'], 'item_name': line['item_name'], 'grams': line['grams']})
        linked_by_entry = {r['linked_entry_id']: {'id': r['id'], 'status': r['status']} for r in c.execute(
            f'SELECT linked_entry_id,id,status FROM workflow_documents WHERE linked_entry_id IN ({marks})', ids)}
        articles = {r['production_item_id']: dict(r) for r in c.execute(
            'SELECT * FROM workflow_articles WHERE production_item_id IS NOT NULL')}
        for identity in ids:
            entry = {**entries_by_id[identity], 'items': lines_by_entry.get(identity, []), 'record_ref': f'entry:{identity}'}
            issue = ''
            try:
                values = _outputs(entry, articles)
            except ValueError as exc:
                values = []; issue = str(exc)
            linked = linked_by_entry.get(identity)
            rows.append({'entry': entry, 'outputs': values, 'linked_document': linked,
                         'issue': issue, 'can_link': not issue and linked is None})
    return {'rows': rows, 'total': total, 'offset': offset, 'limit': limit}
