"""The single-file sketch is generated from the multi-file source; guard against drift and leaks."""
import importlib.util

from test_production_discovery import ROOT

FIRMWARE = ROOT / 'firmware/wifi-thermo'
spec = importlib.util.spec_from_file_location('make_single', FIRMWARE / 'make_single.py')
make_single = importlib.util.module_from_spec(spec)
spec.loader.exec_module(make_single)


def test_single_file_inlines_headers_but_keeps_secrets_separate():
    text = make_single.build()
    assert '#include "root_ca.h"' not in text and '#include "thermo_payload.h"' not in text
    assert 'ROOT_CA_ISRG_X1' in text and 'buildPayload' in text
    assert text.count('#include "secrets.h"') == 1 and '__has_include("secrets.h")' in text
    assert '#pragma once' not in text


def test_single_file_contains_no_credentials():
    text = make_single.build()
    example = (FIRMWARE / 'secrets.h.example').read_text()
    assert 'THERMO_TOKEN "tk_isi-token-dari-website"' in example
    assert 'tk_7' not in text and 'THERMO_TOKEN' not in text.replace('THERMO_TOKEN)', '')
