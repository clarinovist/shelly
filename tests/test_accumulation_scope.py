"""Production UI uses shift additions, not hourly or aggregate overwrites."""
from pathlib import Path


def test_no_hourly_fallback_in_production_ui_and_addition_contract():
    root=Path(__file__).resolve().parents[1]
    js=(root/'app/static/production.js').read_text()
    assert "view: 'shift'" in js
    assert 'request_key:requestKey' in js
    assert "'production/shifts/entries'" in js
    assert 'production/records' not in js
    assert 'Masukkan tambahan hasil, bukan total shift.' in js and 'Riwayat input' in js
    assert 'data-history-edit' in (root/'app/static/production-history.js').read_text()
