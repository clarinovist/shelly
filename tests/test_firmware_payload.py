"""The ESP32 payload builder is plain C++; compile it here and send its output to the real ingest API."""
import shutil
import subprocess

import pytest

from test_app import client
from test_production_discovery import ROOT
from test_thermo import no_ingest_spacing, register  # noqa: F401  (autouse fixture)

CXX = shutil.which('c++') or shutil.which('g++') or shutil.which('clang++')
pytestmark = pytest.mark.skipif(not CXX, reason='no C++ compiler available')


@pytest.fixture(scope='module')
def payload_tool(tmp_path_factory):
    binary = tmp_path_factory.mktemp('firmware') / 'payload_check'
    subprocess.run([CXX, '-std=c++17', '-Wall', '-Wextra', '-Werror', str(ROOT / 'tests/firmware/payload_check.cpp'), '-o', str(binary)],
                   check=True)
    return binary


def run(tool, scenario):
    return subprocess.run([str(tool), scenario], capture_output=True, text=True, check=True).stdout


def post(client, token, body):
    return client.post('/shelly/api/thermo/ingest', content=body,
                       headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})


def test_firmware_payload_is_accepted_and_stored(client, payload_tool):
    headers, token = register(client)
    assert post(client, token, run(payload_tool, 'ok')).status_code == 204
    units = {u['unit']: u for u in client.get('/shelly/api/thermo/dashboard', headers=headers).json()['devices'][0]['units']}
    assert (units[1]['pv'], units[1]['sv'], units[1]['run']) == (27, 31, 0)
    assert (units[2]['pv'], units[2]['sv'], units[2]['run']) == (24, 7, 1)
    assert client.get('/shelly/api/thermo/dashboard', headers=headers).json()['devices'][0]['rssi'] == -61


def test_firmware_failed_reads_become_null(client, payload_tool):
    headers, token = register(client)
    assert post(client, token, run(payload_tool, 'unit1-failed')).status_code == 204
    units = {u['unit']: u for u in client.get('/shelly/api/thermo/dashboard', headers=headers).json()['devices'][0]['units']}
    assert units[1]['pv'] is None and units[1]['sv'] is None and units[1]['run'] is None
    assert units[2]['pv'] == 24


def test_firmware_negative_temperatures_roundtrip(client, payload_tool):
    headers, token = register(client)
    assert post(client, token, run(payload_tool, 'negative')).status_code == 204
    units = {u['unit']: u for u in client.get('/shelly/api/thermo/dashboard', headers=headers).json()['devices'][0]['units']}
    assert units[2]['pv'] == -12 and units[2]['sv'] == -5


def test_firmware_reports_overflow_instead_of_truncating(payload_tool):
    assert run(payload_tool, 'tiny-buffer').strip() == 'OVERFLOW'


def test_firmware_current_is_sent_only_when_enabled_and_formatted_in_amps(client, payload_tool):
    assert 'current_a' not in run(payload_tool, 'ok')
    headers, token = register(client)
    assert post(client, token, run(payload_tool, 'ct-ok')).status_code == 204
    units = {u['unit']: u for u in client.get('/shelly/api/thermo/dashboard', headers=headers).json()['devices'][0]['units']}
    assert units[1]['current_a'] == 12.3 and units[2]['current_a'] == 0.5


def test_firmware_failed_current_read_becomes_null(client, payload_tool):
    headers, token = register(client)
    assert post(client, token, run(payload_tool, 'ct-failed')).status_code == 204
    units = {u['unit']: u for u in client.get('/shelly/api/thermo/dashboard', headers=headers).json()['devices'][0]['units']}
    assert units[1]['current_a'] is None and units[1]['pv'] == 27
