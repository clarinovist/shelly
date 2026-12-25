"""Static and node-executed contracts for the dashboard's read-only view of stock adjustments."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from test_inventory_workspace import view

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / 'app' / 'static'
NODE = shutil.which('node')
HARNESS = """
const fs = require('fs'), vm = require('vm');
const [view, app] = process.argv.slice(1).map(path => fs.readFileSync(path, 'utf8'));
const context = vm.createContext({});
context.window = context;
vm.runInContext(app.match(/^const esc = .*$/m)[0], context);
vm.runInContext(view, context);
const row = {reported_by: 'gudang:<b>admin</b>', payload: {previous: '12.5', counted: '10', delta: '-2.5',
  reason: 'Rusak <img src=x onerror=alert(1)>', lines: [{unit: 'kg', quantity: '-2.5', role: 'adjustment'}]}};
const view_ = context.workflowView;
console.log(JSON.stringify({
  kinds: view_.kinds, roles: view_.roles, summary: view_.adjustmentSummary(row),
  signed: ['-2.5', '3', '0', '1.25', null].map(value => view_.signed(value)),
  stock: [['1250', 'kg'], ['1234567.000125', 'kg'], ['0', 'kg'], [null, 'kg'], ['5', '<b>']].map(([value, unit]) => view_.stockAmount(value, unit)),
}));
"""


def source(name):
    return (STATIC / name).read_text()


def rendered():
    if NODE is None:
        pytest.skip('node tidak tersedia')
    result = subprocess.run([NODE, '-e', HARNESS, str(STATIC / 'production-workflow-view.js'), str(STATIC / 'app.js')],
                            capture_output=True, text=True, timeout=30, check=True)
    return json.loads(result.stdout)


def test_view_labels_cover_the_adjustment_kind_and_role():
    text = source('production-workflow-view.js')
    assert "adjustment:'Penyesuaian Stok'" in text
    assert "adjustment:'Penyesuaian'" in text


def test_moves_filter_offers_adjustments_but_nothing_creates_documents():
    doc = view()
    filter_kind = [n.attrs.get('value') for n in doc.by_id('wf-filter-kind').walk() if n.tag == 'option']
    assert filter_kind == ['stock', 'receipt', 'shipment', 'adjustment', 'production']
    assert 'Penyesuaian Stok' in doc.by_id('wf-filter-kind').text
    nodes = list(doc.root.walk())
    assert not [n for n in nodes if any(name in n.attrs for name in ('data-wf-kind', 'data-wf-quick'))]
    assert 'adjustment' not in [n.attrs['data-wf-tab'] for n in nodes if 'data-wf-tab' in n.attrs]


def test_editor_and_source_picker_are_gone_so_no_role_can_offer_the_adjustment_role():
    assert not (STATIC / 'production-workflow-editor.js').exists()
    assert not (STATIC / 'production-inventory-sources.js').exists()
    assert 'createWorkflowEditor' not in source('production-workflow.js')


def test_detail_uses_the_adjustment_summary_and_leaves_only_admin_actions():
    text = source('production-workflow.js')
    assert "adjustment=row.kind==='adjustment'" in text
    assert 'workflowView.adjustmentSummary(row)' in text
    assert "$('wf-post').hidden=!admin()||adjustment;" in text
    assert "$('wf-edit')" not in text  # no draft correction from this page
    assert "$('wf-actions').hidden=!admin()||row.status==='cancelled';" in text  # admin may still cancel


def test_list_and_movement_history_resolve_the_kind_label():
    assert "workflowView.kinds[r.kind]" in source('production-workflow-list.js')
    assert "workflowView.kinds[r.kind]" in source('production-materials.js')
    assert "workflowView.signed(l.quantity)" in source('production-workflow-list.js')
    assert 'p.customer||p.notes||p.reason' in source('production-workflow-list.js')


def test_password_target_lists_the_warehouse_admin_for_admins_only():
    line = next(l for l in source('app.js').splitlines() if "$('password-target').innerHTML" in l)
    admin_options, other = line.split(' : ', 1)
    assert '<option value="admin-gudang">admin-gudang</option>' in admin_options
    assert 'admin-gudang' not in other


def test_the_page_still_has_no_inline_script_or_external_source():
    for name in ('production-workflow-view.js', 'production-workflow.js', 'production-workflow-list.js'):
        assert not re.search(r'https?://|<script|\bstyle=', source(name))


def test_view_labels_and_signed_quantities_execute_correctly():
    out = rendered()
    assert out['kinds']['adjustment'] == 'Penyesuaian Stok' and out['roles']['adjustment'] == 'Penyesuaian'
    assert out['signed'] == ['-2,5', '+3', '0', '+1,25', 'Belum diukur']
    summary = out['summary']
    for expected in ('Stok tercatat sebelumnya: 12,5 kg', 'Hasil hitung fisik: 10 kg', 'Selisih: -2,5 kg',
                     'Alasan: Rusak', 'Pelapor awal: gudang:'):
        assert expected in summary
    assert '<b>' not in summary and '<img' not in summary
    assert '&lt;img src=x onerror=alert(1)&gt;' in summary and 'undefined' not in summary


def test_stock_amounts_carry_their_unit_and_never_turn_unknown_into_zero():
    known, precise, empty, unknown, hostile = rendered()['stock']
    assert '1.250 kg' in known and '<strong' in known
    assert '1.234.567,000125 kg' in precise
    assert '0 kg' in empty
    assert 'Belum diketahui' in unknown and not re.search(r'\d', re.sub(r'<[^>]*>', '', unknown))
    assert '<b>' not in hostile and '&lt;b&gt;' in hostile
