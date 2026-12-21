import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('shelly_release_remote', ROOT / 'scripts/release_remote.py')
remote = importlib.util.module_from_spec(spec)
spec.loader.exec_module(remote)


def test_cleanup_preflight_precedes_deletion(monkeypatch, tmp_path):
    releases = tmp_path / 'releases'
    release_dir = releases / 'candidate-release'
    release_dir.mkdir(parents=True)
    old_release = releases / 'old-release'
    old_release.mkdir()
    backups = tmp_path / 'data/backups'
    backups.mkdir(parents=True)
    (backups / 'shelly-1.sqlite3').write_bytes(b'not sqlite')
    (release_dir / 'manifest.json').write_text(json.dumps({
        'release_id': 'candidate-release', 'candidate_image': 'new', 'base_image': 'old',
        'candidate_tag': 'suryakita-shelly:new', 'rollback_tag': 'suryakita-shelly:old',
    }))
    (release_dir / 'rollback-code.sh').write_text('#!/bin/sh\n')
    monkeypatch.setattr(remote, 'ROOT', tmp_path)
    monkeypatch.setattr(remote, 'RELEASES', releases)
    monkeypatch.setattr(remote, 'container_info', lambda: {'Image':'new','State':{'Health':{'Status':'healthy'}}})
    monkeypatch.setattr(remote, 'output', lambda *args: 'old')
    try:
        remote.cleanup('candidate-release')
    except remote.sqlite3.DatabaseError:
        pass
    else:
        raise AssertionError('invalid backup must block cleanup')
    assert old_release.exists()


def test_cleanup_rechecks_image_ids_after_removing_tags(monkeypatch, tmp_path):
    releases = tmp_path / 'releases'
    release_dir = releases / 'candidate-release'
    release_dir.mkdir(parents=True)
    (release_dir / 'manifest.json').write_text(json.dumps({
        'release_id': 'candidate-release', 'candidate_image': 'new', 'base_image': 'old',
        'candidate_tag': 'suryakita-shelly:new', 'rollback_tag': 'suryakita-shelly:old',
    }))
    (release_dir / 'rollback-code.sh').write_text('#!/bin/sh\n')
    monkeypatch.setattr(remote, 'ROOT', tmp_path)
    monkeypatch.setattr(remote, 'RELEASES', releases)
    monkeypatch.setattr(remote, 'container_info', lambda: {'Image':'new','State':{'Health':{'Status':'healthy'}}})
    listings = iter([
        'suryakita-shelly:local|new\nsuryakita-shelly:new|new\nsuryakita-shelly:old|old\nsuryakita-shelly:stale|stale',
        'suryakita-shelly:local|new\nsuryakita-shelly:new|new\nsuryakita-shelly:old|old',
        'suryakita-shelly:local|new\nsuryakita-shelly:new|new\nsuryakita-shelly:old|old',
    ])
    def fake_output(*args):
        if args[:3] == ('docker', 'image', 'inspect'):
            return 'old'
        if args[:2] == ('docker', 'images'):
            return next(listings)
        raise AssertionError(args)
    removed = []
    monkeypatch.setattr(remote, 'output', fake_output)
    monkeypatch.setattr(remote, 'run', lambda *args, **kwargs: removed.append(args))

    remote.cleanup('candidate-release')

    assert removed == [('docker', 'image', 'rm', 'suryakita-shelly:stale')]
    assert json.loads((release_dir / 'cleanup.json').read_text())['completed']


def fake_root(tmp_path):
    (tmp_path / 'app').mkdir()
    (tmp_path / 'app/main.py').write_text('x')
    (tmp_path / '.env').write_text('A=1')
    for name in remote.DEPLOY_FILES:
        (tmp_path / name).write_text(name)
    (tmp_path / 'data').mkdir()
    with remote.closing(remote.sqlite3.connect(tmp_path / 'data/shelly.sqlite3')) as c, c:
        c.execute('CREATE TABLE telegram_sessions (expires REAL)')
        c.execute('CREATE TABLE telegram_outbox (sent REAL, attempts INTEGER)')
        c.execute('CREATE TABLE settings (id INTEGER, value TEXT)')
    return tmp_path


def test_database_state_ignores_only_declared_new_tables(monkeypatch, tmp_path):
    monkeypatch.setattr(remote, 'ROOT', fake_root(tmp_path))
    before = remote.database_state()
    with remote.closing(remote.sqlite3.connect(tmp_path / 'data/shelly.sqlite3')) as c, c:
        c.execute('CREATE TABLE thermo_samples (device TEXT, ts REAL)')
        c.execute('CREATE INDEX thermo_samples_ts ON thermo_samples(ts)')
    assert remote.database_state()['schema'] != before['schema']
    after = remote.database_state(['thermo_samples'])
    assert after['schema'] == before['schema'] and after['tables'] == before['tables']
    with remote.closing(remote.sqlite3.connect(tmp_path / 'data/shelly.sqlite3')) as c, c:
        c.execute('CREATE TABLE surprise (x)')
    assert remote.database_state(['thermo_samples'])['schema'] != before['schema']


def test_restore_source_removes_added_files_and_restores_changed_ones(monkeypatch, tmp_path):
    (tmp_path / 'live').mkdir()
    root = fake_root(tmp_path / 'live')
    release = tmp_path / 'release'
    (release / 'previous/app').mkdir(parents=True)
    (release / 'previous/app/main.py').write_text('old')
    (root / 'app/thermo.py').write_text('new file')
    (root / 'app/main.py').write_text('new main')
    monkeypatch.setattr(remote, 'ROOT', root)
    manifest = {'release_id': 'r1', 'files': {'app/main.py': 'h', 'app/thermo.py': 'h'}, 'added_files': ['app/thermo.py']}
    remote.restore_source(release, manifest)
    assert not (root / 'app/thermo.py').exists() and (root / 'app/main.py').read_text() == 'old'
    remote.restore_source(release, manifest)  # idempotent when the added file is already gone


def test_database_state_ignores_altered_table_columns_but_not_other_changes(monkeypatch, tmp_path):
    monkeypatch.setattr(remote, 'ROOT', fake_root(tmp_path))
    with remote.closing(remote.sqlite3.connect(tmp_path / 'data/shelly.sqlite3')) as c, c:
        c.execute('CREATE TABLE thermo_units (device TEXT)')
    before = remote.database_state()
    with remote.closing(remote.sqlite3.connect(tmp_path / 'data/shelly.sqlite3')) as c, c:
        c.execute('ALTER TABLE thermo_units ADD COLUMN current_a REAL')
    manifest = {'altered_tables': ['thermo_units'], 'new_tables': []}
    assert remote.database_state()['schema'] != before['schema']
    assert remote.database_state(remote.schema_ignored(manifest))['schema'] == remote.database_state(['thermo_units'])['schema']
    with remote.closing(remote.sqlite3.connect(tmp_path / 'data/shelly.sqlite3')) as c, c:
        c.execute('ALTER TABLE settings ADD COLUMN surprise TEXT')
    assert remote.database_state(remote.schema_ignored(manifest))['schema'] != before['schema']


def test_state_for_is_stable_across_an_altered_table_but_flags_other_changes(monkeypatch, tmp_path):
    monkeypatch.setattr(remote, 'ROOT', fake_root(tmp_path))
    with remote.closing(remote.sqlite3.connect(tmp_path / 'data/shelly.sqlite3')) as c, c:
        c.execute('CREATE TABLE thermo_units (device TEXT)')
    manifest = {'altered_tables': ['thermo_units']}
    before = remote.state_for(manifest)
    with remote.closing(remote.sqlite3.connect(tmp_path / 'data/shelly.sqlite3')) as c, c:
        c.execute('ALTER TABLE thermo_units ADD COLUMN current_a REAL')
    remote.unchanged(before, remote.state_for(manifest), ('tables', 'schema', 'env', 'deploy'))
    with remote.closing(remote.sqlite3.connect(tmp_path / 'data/shelly.sqlite3')) as c, c:
        c.execute('ALTER TABLE settings ADD COLUMN surprise TEXT')
    try:
        remote.unchanged(before, remote.state_for(manifest), ('schema',))
    except RuntimeError:
        pass
    else:
        raise AssertionError('unexpected schema change must be caught')


def test_sigterm_is_a_recoverable_system_exit():
    with pytest.raises(SystemExit) as error:
        remote._terminate()
    assert error.value.code == 143
