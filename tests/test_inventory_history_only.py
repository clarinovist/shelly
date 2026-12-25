"""Static contracts: the dashboard's Stok workspace is history-only (no document writing paths)."""
import re
from pathlib import Path

from test_inventory_workspace import ids, view

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / 'app' / 'static'
WORKFLOW_SCRIPTS = ('production-workflow.js', 'production-workflow-list.js', 'production-workflow-view.js',
                    'production-materials.js', 'production-openings.js')
GENERATED_ID_SUFFIXES = ('-size', '-next', '-prev', '-search', '-filter', '-clear')


def source(name):
    return (STATIC / name).read_text()


def test_every_script_and_stylesheet_in_the_page_exists_on_disk():
    html = source('index.html')
    references = re.findall(r'(?:src|href)="/shelly/static/([^"?#]+)', html)
    assert 'production-workflow.js' in references
    missing = [name for name in references if not (STATIC / name).is_file()]
    assert missing == []


def test_deleted_modules_are_not_loaded_by_the_page():
    html = source('index.html')
    assert 'production-workflow-editor.js' not in html
    assert 'production-inventory-sources.js' not in html


def test_every_element_the_workflow_scripts_look_up_exists_in_the_template():
    template = ids(view())
    wanted = set()
    for name in WORKFLOW_SCRIPTS:
        wanted |= set(re.findall(r"'(wf-[a-z0-9-]*[a-z0-9])'", source(name)))  # $('id') and pager id lists
    wanted = {i for i in wanted if not i.endswith(GENERATED_ID_SUFFIXES)}
    assert wanted
    assert sorted(wanted - template) == []


def test_workflow_page_has_no_document_writing_path():
    text = source('production-workflow.js')
    assert 'production/config' not in text  # the editor's operator list is no longer loaded
    assert 'request_key' not in text and 'randomUUID' not in text
    assert "'PUT'" not in text and '"PUT"' not in text
    assert re.findall(r'method:[^,}]+', text) == ["method:'POST'"]
    assert 'documents/${row.id}/${action}' in text  # the only write is admin cancel/post of an existing document
    for name in ('production-workflow-list.js', 'production-workflow-view.js'):
        assert 'method:' not in source(name)


def test_history_listeners_are_wired_once():
    text = source('production-workflow.js')
    for wiring in ("forEach(b=>b.addEventListener('click',()=>tab(b.dataset.wfTab)))", "$('wf-filter').addEventListener('submit'",
                   "$('wf-filter-month').addEventListener('change'", "$('wf-documents').addEventListener('click'",
                   "$('wf-refresh').addEventListener('click',refresh)", "$('wf-cancel').addEventListener('click'",
                   "$('wf-post').addEventListener('click'"):
        assert text.count(wiring) == 1, wiring


def test_every_role_lands_on_the_stock_list_without_operator_shortcuts():
    text = source('production-workflow.js')
    assert 'operatorMode' not in text and 'wf-operator-home' not in text
    assert 'canWrite' not in text
    assert "tab('stock',false)" in text


def test_date_and_catalog_context_open_the_matching_section():
    text = source('production-workflow.js')
    assert "if(context.catalog)tab('stock')" in text
    assert "showMoves({kind:'stock',start_day:context.day,end_day:context.day})" in text
    assert "shift_number:kind==='production'?$('wf-filter-shift').value:''" in text


def test_page_description_points_input_to_the_warehouse_app():
    line = next(l for l in source('app.js').splitlines() if l.lstrip().startswith('inventory:'))
    assert "['Stok', 'Stok'," in line
    assert 'riwayat keluar masuk' in line and 'Aplikasi Gudang' in line
