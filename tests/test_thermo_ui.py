"""Static contracts for the Suhu workspace; roles and data stay server-owned."""
from test_production_discovery import document, ROOT


def test_thermo_page_is_wired_into_navigation_and_assets():
    doc = document()
    nav = [n for n in doc.root.walk() if n.attrs.get('data-page') == 'thermo' and n.tag == 'button']
    assert len(nav) == 1 and 'Suhu' in nav[0].text
    page = doc.by_id('page-thermo')
    assert 'hidden' in page.attrs and 'page-content' in page.attrs['class']
    scripts = [n.attrs.get('src') for n in doc.root.walk() if n.tag == 'script']
    assert '/shelly/static/thermo.js' in scripts
    for name in ('thermo-devices', 'thermo-chart', 'thermo-form', 'thermo-token-value', 'thermo-admin-list'):
        assert doc.by_id(name) in list(page.walk())
    assert 'hidden' in doc.by_id('thermo-admin').attrs
    assert 'readonly' in doc.by_id('thermo-token-value').attrs


def test_thermo_markup_respects_csp_and_has_no_control_surface():
    page_nodes = list(document().by_id('page-thermo').walk())
    assert not [n for n in page_nodes if 'style' in n.attrs or n.tag == 'script' or any(k.startswith('on') for k in n.attrs)]
    script = (ROOT / 'app/static/thermo.js').read_text()
    assert "thermo/ingest" not in script and "'/shelly/api/' + 'thermo/devices'" not in script
    assert 'innerHTML' in script and script.count('esc(') >= 10


def test_every_thermo_asset_exists():
    for name in ('thermo.js', 'thermo.css'):
        assert (ROOT / 'app/static' / name).is_file()
    assert '/shelly/static/thermo.css' in (ROOT / 'app/static/index.html').read_text()


def test_thermo_ui_shows_heater_current_only_when_reported():
    script = (ROOT / 'app/static/thermo.js').read_text()
    assert 'current_a != null' in script and 'Arus heater' in script
