"""Frontend grouping contracts; role checks and mutations remain server-owned."""
from test_production_discovery import document


def ancestor_section(node):
    while node:
        if 'data-section-group' in node.attrs:
            return node.attrs.get('data-section-group'), node.attrs.get('data-section')
        node = node.parent


def test_settings_categories_preserve_single_system_form_and_separate_owner_password():
    doc = document()
    for name, category in [('settings-energy', 'energy'), ('settings-alarms', 'alarms'),
                           ('settings-telegram', 'telegram'), ('settings-system', 'account')]:
        assert ancestor_section(doc.by_id(name)) == ('settings', category)
    system_ids = {n.attrs.get('id') for n in doc.by_id('settings-form').walk()}
    assert {'site_name', 'tariff_mode', 'telegram_token', 'telegram_enabled', 'power_limit_kw'} <= system_ids
    assert not {'owners-form', 'password-form'} & system_ids
    assert ancestor_section(doc.by_id('owners-form')) == ('settings', 'telegram')
    assert ancestor_section(doc.by_id('password-form')) == ('settings', 'account')
    assert 'open' not in doc.by_id('owner-editor').attrs


def test_production_starts_with_reports_and_separates_setup_from_daily_input():
    doc = document()
    for name in ('production-filter', 'production-table', 'production-audit-panel'):
        assert ancestor_section(doc.by_id(name)) == ('production', 'report')
    assert ancestor_section(doc.by_id('production-entry')) == ('production', 'entry')
    for name in ('production-workers-panel', 'production-shift-settings', 'production-settings'):
        assert ancestor_section(doc.by_id(name)) == ('production', 'manage')
    buttons = [n for n in doc.by_id('page-production').walk() if n.attrs.get('class') == 'section-button']
    assert [b.attrs['data-section-target'] for b in buttons] == ['production:report', 'production:history', 'production:entry', 'production:manage']
    assert buttons[0].attrs['aria-pressed'] == 'true'
    assert 'data-production-admin' not in buttons[1].attrs
    assert 'data-production-write' in buttons[2].attrs
    assert 'data-production-admin' in buttons[3].attrs
    assert doc.by_id('production-workflow') in list(doc.by_id('page-inventory').walk())
    assert doc.by_id('production-workflow') not in list(doc.by_id('page-production').walk())
    assert ancestor_section(doc.by_id('production-history-filter')) == ('production', 'history')
    assert ancestor_section(doc.by_id('production-items-settings')) == ('production', 'manage')


def test_inventory_is_a_main_workspace_with_honest_date_navigation():
    doc = document()
    nodes = list(doc.root.walk())
    assert [n.attrs['data-page'] for n in nodes if 'data-page' in n.attrs] == [
        'overview', 'history', 'thermo', 'production', 'inventory', 'alerts', 'settings']
    assert doc.by_id('production-inventory-link').attrs['type'] == 'button'
    assert 'tanggal ini' in doc.by_id('production-inventory-link').text


def test_all_category_actions_have_existing_targets_and_button_semantics():
    doc = document()
    nodes = list(doc.root.walk())
    for button in nodes:
        if 'data-section-target' not in button.attrs:
            continue
        assert button.tag == 'button' and button.attrs['type'] == 'button'
        group, section = button.attrs['data-section-target'].split(':')
        assert any(n.attrs.get('data-section-group') == group and section in n.attrs.get('data-section', '').split() for n in nodes)
        if 'data-open-disclosure' in button.attrs:
            assert doc.by_id(button.attrs['data-open-disclosure']).tag == 'details'


def test_production_worker_disclosure_uses_hapus_not_delete_copy():
    panel = document().by_id('production-workers-panel')
    assert 'Tambah / ubah operator · Hapus tersedia' in panel.text
    assert 'Delete tersedia' not in panel.text
