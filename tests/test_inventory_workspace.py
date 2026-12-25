"""Inventory presentation contracts; no schema or business-rule replacement."""
from pathlib import Path

from test_production_discovery import Document, document

ROOT = Path(__file__).resolve().parents[1]


HISTORY_NOTE = ('Stok bertambah otomatis dari laporan Produksi. Barang masuk, kiriman, dan penyesuaian '
                'dicatat di Aplikasi Gudang.')
REMOVED_PARTS = ('wf-advanced-nav', 'wf-stock-list', 'wf-recap-summary', 'wf-catalog-title', 'wf-list-title')
WRITE_CONTROLS = ('wf-operator-home', 'wf-source-open', 'wf-sources-panel', 'wf-resume', 'wf-create', 'wf-manual-help',
                  'wf-editor', 'wf-form', 'wf-save', 'wf-new', 'wf-kind-dialog', 'wf-edit')
WRITE_ATTRIBUTES = ('data-wf-quick', 'data-wf-quick-view', 'data-wf-kind')


def view():
    text = (ROOT / 'app/static/production-workflow-view.js').read_text()
    return Document(text.split('template: `', 1)[1].rsplit('`', 1)[0])


def ids(doc):
    return {n.attrs['id'] for n in doc.root.walk() if 'id' in n.attrs}


def test_stock_tab_has_two_sections_and_one_hidden_catalog_editor():
    doc = view()
    nodes = list(doc.root.walk())
    tabs = [n for n in nodes if 'data-wf-tab' in n.attrs]
    assert [n.attrs['data-wf-tab'] for n in tabs] == ['stock', 'moves']
    assert [n.text for n in tabs] == ['Stok barang', 'Keluar masuk stok']
    assert [n.attrs['aria-pressed'] for n in tabs] == ['true', 'false']
    panels = [n for n in nodes if 'data-wf-panel' in n.attrs]
    assert [(n.attrs['data-wf-panel'], 'hidden' in n.attrs) for n in panels] == [('stock', False), ('moves', True)]
    assert doc.by_id('wf-catalog-list') in list(panels[0].walk())
    assert doc.by_id('wf-documents') in list(panels[1].walk())
    assert not set(REMOVED_PARTS) & ids(doc)
    assert not [n for n in nodes if n.tag == 'details' and 'workspace-help' in n.attrs.get('class', '')]
    assert 'hidden' in doc.by_id('wf-article-editor').attrs
    assert doc.by_id('wf-article-create').attrs['aria-controls'] == 'wf-article-editor'
    assert doc.by_id('wf-article-create').text == '+ Barang baru'
    assert doc.by_id('wf-article-feedback') not in list(doc.by_id('wf-article-editor').walk())
    all_ids = [n.attrs['id'] for n in nodes if 'id' in n.attrs]
    assert len(all_ids) == len(set(all_ids))
    for form in (n for n in nodes if n.tag == 'form'):
        assert not any(n.tag == 'form' for n in list(form.walk())[1:])


def test_new_goods_default_to_finished_goods_and_other_kinds_stay_selectable():
    options = [n for n in view().by_id('wf-article-kind').walk() if n.tag == 'option']
    assert [n.attrs['value'] for n in options] == ['material', 'product', 'afal']
    assert [n.attrs['value'] for n in options if 'selected' in n.attrs] == ['product']


def test_stock_moves_filter_defaults_to_stock_documents_and_keeps_report_copies_reachable():
    doc = view()
    options = [n for n in doc.by_id('wf-filter-kind').walk() if n.tag == 'option']
    assert [(n.attrs['value'], n.text) for n in options] == [
        ('stock', 'Semua keluar masuk'), ('receipt', 'Barang Masuk'), ('shipment', 'Kirim Stok'),
        ('adjustment', 'Penyesuaian Stok'), ('production', 'Hasil Produksi (dari laporan)')]
    assert not any('selected' in n.attrs for n in options)
    assert 'hidden' not in doc.by_id('wf-filter-kind-field').attrs
    assert 'hidden' in doc.by_id('wf-filter-shift-field').attrs
    assert doc.by_id('wf-filter-shift') in list(doc.by_id('wf-filter-shift-field').walk())
    assert doc.by_id('wf-filter-product') not in list(doc.by_id('wf-filter-shift-field').walk())


def test_report_history_shows_totals_of_the_whole_filter_result():
    page = document()
    total, days = page.by_id('production-history-total'), page.by_id('production-history-days')
    assert 'hidden' in total.attrs and 'hidden' in days.attrs
    assert days.tag == 'details' and 'panel' in days.attrs['class'].split() and 'open' not in days.attrs
    assert next(n for n in days.walk() if n.tag == 'summary').text == 'Total per tanggal'
    assert [n.text for n in days.walk() if n.tag == 'th'] == ['Tanggal', 'Jumlah laporan', 'Total kg']
    assert page.by_id('production-history-days-list') in list(days.walk())
    order = [n.attrs.get('id') for n in page.root.walk() if n.attrs.get('id', '').startswith('production-history-')]
    at = order.index('production-history-applied')
    assert order[at + 1:at + 3] == ['production-history-total', 'production-history-days']


def test_old_tab_name_is_gone_from_the_app():
    sources = [p for p in (ROOT / 'app').rglob('*') if p.suffix in ('.py', '.js', '.html', '.css', '.webmanifest')]
    assert sources
    assert [p.name for p in sources if 'persediaan' in p.read_text().lower()] == []
    assert '<span class="nav-text">Stok</span>' in (ROOT / 'app/static/index.html').read_text()


def test_inventory_template_has_no_document_writing_controls():
    doc = view()
    assert not set(WRITE_CONTROLS) & ids(doc)
    nodes = list(doc.root.walk())
    assert not [n for n in nodes if any(name in n.attrs for name in WRITE_ATTRIBUTES)]
    forms = {n.attrs.get('id') for n in nodes if n.tag == 'form'}
    assert forms == {'wf-filter', 'wf-article-form', 'wf-opening-form'}
    assert {'wf-post', 'wf-cancel'} <= ids(doc)  # admin-only actions on existing documents


def test_stock_tab_states_where_stock_is_recorded():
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
