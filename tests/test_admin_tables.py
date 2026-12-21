"""Static contracts for compact admin lists; no runtime or network imports."""
from pathlib import Path

import pytest
from test_production_discovery import document

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('editor,form,listing', [
    ('production-worker-editor','production-worker-form','production-worker-list'),
    ('production-reporter-editor','production-reporter-form','production-reporter-list'),
    ('owner-editor','owners-form','owners-list'),
])
def test_editors_start_collapsed_and_feedback_remains_visible(editor, form, listing):
    doc = document()
    node = doc.by_id(editor)
    assert node.tag == 'details' and 'open' not in node.attrs
    assert node.children[0].tag == 'summary'
    assert doc.by_id(form) in list(node.walk())
    assert doc.by_id(listing) not in list(node.walk())
    feedback = 'owner-feedback' if form == 'owners-form' else form.replace('-form','-feedback')
    assert doc.by_id(feedback) not in list(node.walk())
    assert doc.by_id(feedback).attrs.get('role') == 'status'


def test_shared_table_assets_load_before_consumers():
    doc = document()
    scripts = [n.attrs['src'] for n in doc.root.walk() if n.tag == 'script' and 'src' in n.attrs]
    shared = scripts.index('/shelly/static/admin-tables.js')
    assert shared > scripts.index('/shelly/static/app.js')
    assert all(shared < scripts.index('/shelly/static/'+name) for name in ('owners.js','production.js','production-items.js'))
    assert any(n.attrs.get('href') == '/shelly/static/admin-tables.css' for n in doc.root.walk())


def test_all_rosters_use_shared_pagination_not_unbounded_cards():
    for file, lists in [('production.js',['production-worker-list','production-reporter-list']),
                        ('production-materials.js',['wf-catalog-list']), ('owners.js',['owners-list'])]:
        source = (ROOT/'app/static'/file).read_text()
        for listing in lists:
            assert f"adminTables.create('{listing}'" in source
            assert f"$('{listing}').innerHTML" not in source
