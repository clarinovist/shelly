import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('shelly_release', ROOT / 'scripts/release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def test_risk_classification_uses_runtime_scope_and_added_lines():
    assert release.classify(['README.md', 'app/static/styles.css'], ['app/static/styles.css'], 'auto', '') == ('frontend', 'frontend')
    assert release.classify(['app/static/app.js'], ['app/static/app.js'], 'auto', "+ chart.update('none')") == ('frontend', 'frontend')
    assert release.classify(['app/static/app.js'], ['app/static/app.js'], 'auto', "+ await api('settings',{method:'POST'})") == ('backend', 'backend')
    assert release.classify(['app/static/app.js'], ['app/static/app.js'], 'auto', "- await api('settings',{method:'POST'})\n+ renderOnly()") == ('backend', 'backend')
    assert release.classify(['app/production_api.py'], ['app/production_api.py'], 'auto', '') == ('backend', 'backend')
    with pytest.raises(RuntimeError, match='High-risk'):
        release.classify(['app/db.py'], ['app/db.py'], 'auto', '')
    with pytest.raises(RuntimeError, match='High-risk'):
        release.classify(['app/production_entries.py'], ['app/production_entries.py'], 'auto', '')
    with pytest.raises(RuntimeError, match='High-risk'):
        release.classify(['app/telegram_menu.py'], ['app/telegram_menu.py'], 'auto', '')
    with pytest.raises(RuntimeError, match='High-risk'):
        release.classify(['app/static/app.js'], ['app/static/app.js'], 'auto', '+ rotate token\n')
    with pytest.raises(RuntimeError, match='High-risk'):
        release.classify(['app/static/app.js'], ['app/static/app.js'], 'auto', '- old password flow\n+ replacement\n')
    with pytest.raises(RuntimeError, match='lower than detected'):
        release.classify(['app/production.py'], ['app/production.py'], 'frontend', '')


def test_deployed_base_falls_back_when_retained_release_commit_is_not_local(monkeypatch):
    calls = []
    monkeypatch.setattr(release, 'ssh', lambda command, capture=False: 'deadbee' if 'complete.json' in command else json.dumps({'app/a.py':'hash-a'}))
    def fake_output(*args, **kwargs):
        calls.append(args)
        if args[:2] == ('git','rev-parse'):
            raise release.subprocess.CalledProcessError(1,args)
        if args[:2] == ('git','rev-list'):
            return 'candidate\nolder'
        if args[:2] == ('git','ls-tree'):
            return 'app/a.py'
        raise AssertionError(args)
    monkeypatch.setattr(release, 'output', fake_output)
    monkeypatch.setattr(release.subprocess, 'check_output', lambda args, cwd=None: b'content' if args[-1].startswith('candidate:') else b'old')
    monkeypatch.setattr(release, 'sha_bytes', lambda value: 'hash-a' if value == b'content' else 'hash-old')
    assert release.deployed_base() == 'candidate'


def test_focused_test_and_browser_selection():
    changed = ['app/production_inventory_sources.py', 'app/static/production-workflow.js']
    tests = release.pytest_targets(changed, [])
    assert 'tests/test_telegram_inventory_bridge.py' in tests
    assert release.browser_target(changed, 'backend', None, False) == 'tests/run-production-workflow-browser.py'
    assert release.browser_target(changed, 'backend', None, True) is None
    assert release.pytest_targets(changed, ['tests/test_telegram_inventory_bridge.py']) == ['tests/test_telegram_inventory_bridge.py']
    assert release.pytest_targets(['app/thermo.py'], []) == ['tests/test_thermo.py']
    with pytest.raises(RuntimeError, match='High-risk'):
        release.classify(['app/thermo.py'], ['app/thermo.py'], 'auto', '')


def test_schema_declarations_must_be_added_in_this_release(monkeypatch):
    diff = (
        '+++ b/app/db.py\n'
        "+        CREATE TABLE IF NOT EXISTS thermo_units (id TEXT PRIMARY KEY);\n"
        "+        for table in ('thermo_units', 'thermo_samples'):\n"
        "+            c.execute(f'ALTER TABLE {table} ADD COLUMN current_a REAL')\n"
    )
    monkeypatch.setattr(release, 'output', lambda *args, **kwargs: diff)
    release.validate_schema_diff('base', ['thermo_units'], ['thermo_units', 'thermo_samples'])
    with pytest.raises(RuntimeError, match='not created'):
        release.validate_schema_diff('base', ['settings'], [])
    with pytest.raises(RuntimeError, match='not altered'):
        release.validate_schema_diff('base', [], ['settings'])
    with pytest.raises(RuntimeError, match='not altered'):
        release.validate_schema_diff('base', [], ['thermo_units; DROP TABLE samples'])


def test_release_tooling_change_requires_the_strict_path():
    release.ensure_no_release_tooling(['app/static/app.js', 'README.md'])
    for path in release.RELEASE_TOOL_PATHS:
        with pytest.raises(RuntimeError, match='strict documented path'):
            release.ensure_no_release_tooling(['app/static/app.js', path])


def test_deployed_base_prefers_valid_release_commit(monkeypatch):
    monkeypatch.setattr(release, 'ssh', lambda command, capture=False: '55f8fdc')
    monkeypatch.setattr(release, 'output', lambda *args, **kwargs: '55f8fdc01f2689585f1c53dd90966592e11fbedb')
    assert release.deployed_base() == '55f8fdc01f2689585f1c53dd90966592e11fbedb'


def test_overlay_keeps_base_config_and_replaces_only_selected_files(tmp_path):
    base = tmp_path / 'base.tar'
    output = tmp_path / 'candidate.tar'
    config = {
        'architecture': 'amd64', 'os': 'linux', 'config': {'User': '10001:10001', 'Cmd': ['python']},
        'rootfs': {'type': 'layers', 'diff_ids': ['sha256:' + 'a' * 64]}, 'history': [],
    }
    config_bytes = release.encoded(config)
    base_layer = b'base layer'
    base_layer_hash = release.sha_bytes(base_layer)
    config_hash = release.sha_bytes(config_bytes)
    manifest = {
        'schemaVersion': 2, 'mediaType': 'application/vnd.oci.image.manifest.v1+json',
        'config': {'mediaType': 'application/vnd.oci.image.config.v1+json', 'digest': 'sha256:' + config_hash, 'size': len(config_bytes)},
        'layers': [{'mediaType': 'application/vnd.oci.image.layer.v1.tar+gzip', 'digest': 'sha256:' + base_layer_hash, 'size': len(base_layer)}],
    }
    manifest_bytes = release.encoded(manifest)
    manifest_hash = release.sha_bytes(manifest_bytes)
    index = {'schemaVersion': 2, 'mediaType': 'application/vnd.oci.image.index.v1+json', 'manifests': [
        {'mediaType': manifest['mediaType'], 'digest': 'sha256:' + manifest_hash, 'size': len(manifest_bytes),
         'platform': {'architecture': 'amd64', 'os': 'linux'}}]}
    with release.tarfile.open(base, 'w') as archive:
        for name, value in ((f'blobs/sha256/{base_layer_hash}', base_layer),
                            (f'blobs/sha256/{config_hash}', config_bytes),
                            (f'blobs/sha256/{manifest_hash}', manifest_bytes),
                            ('oci-layout', release.encoded({'imageLayoutVersion': '1.0.0'})),
                            ('index.json', release.encoded(index))):
            release.add_tar(archive, name, value, 1)
    candidate_id = release.build_overlay(base, output, 'sha256:' + manifest_hash,
                                         'suryakita-shelly:test', ['app/__init__.py'], 'abc123')
    assert candidate_id.startswith('sha256:')
    with release.tarfile.open(output) as archive:
        new_index = json.load(archive.extractfile('index.json'))
        new_manifest = json.load(archive.extractfile('blobs/sha256/' + new_index['manifests'][0]['digest'].split(':')[1]))
        new_config = json.load(archive.extractfile('blobs/sha256/' + new_manifest['config']['digest'].split(':')[1]))
        assert new_config['config'] == config['config']
        assert len(new_manifest['layers']) == 2
        layer = archive.extractfile('blobs/sha256/' + new_manifest['layers'][-1]['digest'].split(':')[1]).read()
        with release.tarfile.open(fileobj=release.io.BytesIO(release.gzip.decompress(layer))) as overlay:
            assert overlay.getnames() == ['/app/app/__init__.py']


def test_remote_commands_run_as_root_on_the_biznet_host(monkeypatch):
    calls = []
    monkeypatch.setattr(release, 'run', lambda args, **kwargs: calls.append(tuple(args)))
    release.ssh("cd /opt/shelly && echo 'a b'")
    assert calls[0][-2] == 'biznet-sekolahdesain'
    # Remote login is unprivileged; the whole compound command must be elevated, not just its first word.
    assert release.shlex.split(calls[0][-1]) == ['sudo', '-n', 'sh', '-c', "cd /opt/shelly && echo 'a b'"]


def test_upload_writes_root_owned_release_directories_through_sudo(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(release, 'run', lambda args, **kwargs: calls.append(tuple(args)))
    release.upload_release(tmp_path, 'release-1')
    transfers = [args for args in calls if args[0] == 'rsync']
    assert len(transfers) == 3
    assert all('--rsync-path=sudo -n rsync' in args for args in transfers)
