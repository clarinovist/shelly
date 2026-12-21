"""Inventory presentation contracts; no schema or business-rule replacement."""
from pathlib import Path

from test_production_discovery import Document, document

ROOT = Path(__file__).resolve().parents[1]


HISTORY_NOTE = ('Persediaan di dashboard hanya riwayat. Barang masuk, kiriman, dan penyesuaian stok '
                'dicatat di Aplikasi Gudang.')
WRITE_CONTROLS = ('wf-operator-home', 'wf-source-open', 'wf-sources-panel', 'wf-resume', 'wf-create', 'wf-manual-help',
                  'wf-editor', 'wf-form', 'wf-save', 'wf-new', 'wf-kind-dialog', 'wf-edit')
WRITE_ATTRIBUTES = ('data-wf-quick', 'data-wf-quick-view', 'data-wf-kind')


def view():
    text = (ROOT / 'app/static/production-workflow-view.js').read_text()
    return Document(text.split('template: `', 1)[1].rsplit('`', 1)[0])


def ids(doc):
    return {n.attrs['id'] for n in doc.root.walk() if 'id' in n.attrs}


def test_inventory_has_history_sections_and_one_hidden_catalog_editor():
    doc = view()
    nodes = list(doc.root.walk())
    tabs = [n for n in nodes if 'data-wf-tab' in n.attrs]
    assert [n.attrs['data-wf-tab'] for n in tabs[:6]] == ['receipt', 'production', 'shipment', 'material', 'product', 'recap']
    assert [n.text for n in tabs[:6]] == ['Barang Masuk', 'Hasil Produksi', 'Kirim Stok', 'Bahan Baku', 'Barang Jadi', 'Rekap Produksi']
    assert [n.attrs['data-wf-tab'] for n in tabs[6:]] == ['documents', 'catalog', 'stock']
    assert tabs[0].attrs['aria-pressed'] == 'true'
    panels = [n for n in nodes if 'data-wf-panel' in n.attrs]
    assert all(('hidden' in n.attrs) == (n.attrs['data-wf-panel'] != 'documents') for n in panels)
    assert 'hidden' in doc.by_id('wf-article-editor').attrs
    assert doc.by_id('wf-article-create').attrs['aria-controls'] == 'wf-article-editor'
    assert doc.by_id('wf-article-feedback') not in list(doc.by_id('wf-article-editor').walk())
    all_ids = [n.attrs['id'] for n in nodes if 'id' in n.attrs]
    assert len(all_ids) == len(set(all_ids))
    for form in (n for n in nodes if n.tag == 'form'):
        assert not any(n.tag == 'form' for n in list(form.walk())[1:])


def test_inventory_template_has_no_document_writing_controls():
    doc = view()
    assert not set(WRITE_CONTROLS) & ids(doc)
    nodes = list(doc.root.walk())
    assert not [n for n in nodes if any(name in n.attrs for name in WRITE_ATTRIBUTES)]
    forms = {n.attrs.get('id') for n in nodes if n.tag == 'form'}
    assert forms == {'wf-filter', 'wf-article-form', 'wf-opening-form'}
    assert {'wf-post', 'wf-cancel'} <= ids(doc)  # admin-only actions on existing documents


def test_inventory_states_that_it_is_history_only():
    doc = view()
    note = doc.by_id('wf-history-note')
    assert note.text == HISTORY_NOTE
    assert doc.root.text.count(HISTORY_NOTE) == 1
    for stale in ('Mau catat apa sekarang', 'Draf belum mengubah stok', 'Tidak perlu menyalin laporan kg',
                  'Input manual hanya', 'Cari dan koreksi draf', 'Isian dipertahankan'):
        assert stale not in doc.root.text


def test_inventory_copy_does_not_imply_zero_stock_or_duplicate_production_entry():
    doc = view()
    assert 'Saldo belum diketahui bukan nol' in doc.root.text
    assert 'bukan bukti hubungan' in doc.by_id('wf-link-help').text
    assert doc.by_id('wf-export').attrs['href'] == '/shelly/api/production/workflow/export'
    assert 'Barang jadi untuk laporan' in document().by_id('production-items-settings').text
    assert 'data-goods-catalog' in next(n for n in document().by_id('production-items-settings').walk() if n.tag == 'button').attrs
    assert not any(n.attrs.get('id') == 'production-item-form' for n in document().root.walk())


def test_goods_code_is_automatic_and_read_only():
    doc = view()
    code = doc.by_id('wf-article-code')
    assert 'readonly' in code.attrs and 'required' not in code.attrs
    assert code.attrs['placeholder'] == 'Otomatis saat disimpan'
    assert code.attrs['aria-describedby'] == 'wf-article-code-help'
    assert 'Kode yang sudah ada tetap' in doc.by_id('wf-article-code-help').text


def test_mobile_keeps_history_and_only_hides_notification_navigation():
    css = (ROOT / 'app/static/mobile.css').read_text()
    mobile = css.split('@media (max-width: 767px)', 1)[1]
    assert '.sidebar nav [data-page="alerts"] { display: none; }' in mobile
    assert '[data-page="history"] { display: none' not in mobile
    assert document().by_id('page-alerts')
