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


def test_production_report_reads_month_total_first_and_reference_data_last():
    doc = document()
    nodes = list(doc.by_id('page-production').walk())
    order = ['production-month-card', 'production-filter', 'shift-rating-day', 'shift-rating-body', 'production-table',
             'production-audit-panel', 'shift-rating-history-section', 'operator-recap', 'production-calculation-help']
    positions = [nodes.index(doc.by_id(name)) for name in order]
    assert positions == sorted(positions)
    for name in ('production-month-card', 'shift-rating', 'shift-rating-history-section'):
        assert ancestor_section(doc.by_id(name)) == ('production', 'report')


def test_day_summary_stays_visible_without_ratings_and_has_no_duplicate_metrics():
    doc = document()
    summary = {n.attrs.get('id') for n in doc.by_id('shift-rating').walk()}
    hideable = {n.attrs.get('id') for name in ('shift-rating-body', 'shift-rating-history-section')
                for n in doc.by_id(name).walk()}
    figures = {'production-kg', 'production-count', 'production-intensity', 'production-unit-cost', 'production-stop'}
    assert figures <= summary and not figures & hideable
    assert 'production-table' not in hideable
    ids = {n.attrs.get('id') for n in doc.root.walk()}
    assert not {'shift-rating-figures', 'production-productivity'} & ids
    assert not [n for n in doc.by_id('page-production').walk() if 'metric-card' in n.attrs.get('class', '')]


def test_overview_has_one_card_grid_and_leaves_daily_averages_to_history():
    doc = document()
    overview = list(doc.by_id('page-overview').walk())
    cards = [n for n in overview if 'metric-card' in n.attrs.get('class', '').split()]
    assert len(cards) == 5
    ids = {n.attrs.get('id') for n in overview}
    assert {'today-cost-value', 'today-cost-note', 'daily-history-link'} <= ids
    assert not [i for i in ids if i and i.startswith('daily-average')]
    assert doc.by_id('history-average-energy') in list(doc.by_id('page-history').walk())


def test_telegram_warning_is_hidden_until_the_dashboard_says_it_is_off():
    warning = document().by_id('telegram-status')
    assert 'hidden' in warning.attrs
    assert 'Notifikasi Telegram belum aktif' in warning.text


PRODUCTION_RULE_FIELDS = (
    'efficiency_target_kwh_per_kg', 'efficiency_limit_kwh_per_kg', 'rating_min_kg', 'rating_max_stop_minutes',
    'stop_power_kw', 'stop_min_minutes', 'break_day_start', 'break_day_end', 'break_night_start', 'break_night_end')


def test_production_targets_live_with_production_setup_not_system_settings():
    doc = document()
    panel = doc.by_id('production-rules-panel')
    assert panel.tag == 'details' and 'open' not in panel.attrs
    assert 'data-production-admin' in panel.attrs and 'hidden' in panel.attrs
    assert ancestor_section(panel) == ('production', 'manage')
    form = list(doc.by_id('production-rules-form').walk())
    assert doc.by_id('production-rules-form') in list(panel.walk())
    names = [n.attrs['name'] for n in form if n.tag == 'input']
    assert sorted(names) == sorted(PRODUCTION_RULE_FIELDS)
    assert all(doc.by_id(name).attrs['name'] == name and doc.by_id(name) in form for name in PRODUCTION_RULE_FIELDS)
    assert doc.by_id('efficiency-help') in form and doc.by_id('rating-help') in form
    assert 'disabled' in doc.by_id('production-rules-save').attrs
    assert 'hidden' in doc.by_id('production-rules-reset').attrs
    assert doc.by_id('production-rules-feedback').attrs['role'] == 'status'
    system = list(doc.by_id('settings-form').walk())
    assert not {n.attrs.get('id') for n in system} & set(PRODUCTION_RULE_FIELDS)
    assert doc.by_id('tariff-help') in list(doc.by_id('settings-energy').walk())
    link = doc.by_id('production-rules-link')
    assert link in list(doc.by_id('settings-energy').walk()) and link.attrs['type'] == 'button'
