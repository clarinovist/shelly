"""Compact UI contracts; business calculations and exports are unchanged."""
from test_production_discovery import document


def test_entry_has_one_heading_and_context_before_operator():
    doc = document()
    panel = doc.by_id('production-entry-panel')
    assert panel.tag == 'article'
    assert not any(n.tag == 'summary' for n in panel.children)
    assert doc.by_id('production-entry-title').text == 'Tambah hasil produksi'
    form = list(doc.by_id('production-entry').walk())
    assert form.index(doc.by_id('production-entry-context')) < form.index(doc.by_id('production-entry-operator'))
    assert doc.by_id('production-reason-label').text == 'Catatan (opsional)'
    assert doc.by_id('production-entry').attrs['aria-describedby'] == 'production-edit-state'


def test_report_keeps_quality_and_moves_secondary_information_to_details():
    doc = document()
    table = doc.by_id('production-table').parent
    columns = [n.text for n in table.walk() if n.tag == 'th']
    assert columns == ['Periode (WIB)', 'Produk jadi', 'Operator', 'kWh pabrik', 'Biaya listrik', 'Rp/kg listrik', 'kWh/kg', 'Kualitas', 'Aksi']
    note = doc.by_id('production-historical-note')
    assert note.parent.tag == 'details' and 'open' not in note.parent.attrs
    assert doc.by_id('production-historical-warning').attrs['role'] == 'status'
    assert 'data-production-admin' not in doc.by_id('production-audit-panel').attrs
    assert 'hidden' in doc.by_id('production-audit-panel').attrs


def test_telegram_configuration_has_no_duplicate_heading_and_retains_warning():
    doc = document()
    panel = doc.by_id('production-receiver-panel')
    assert not any(n.tag == 'h2' for n in panel.walk())
    form = doc.by_id('production-config-form')
    assert 'bot khusus' in form.text and 'webhook' in form.text
    assert doc.by_id('production-bot-status') in list(form.walk())
    assert 'Simpan pengaturan' in form.text
