"""Workflow storage v1 -> v2 migration; every write is to pytest's temporary SQLite."""
import importlib.util
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from app import db, production_entries, production_inventory as inventory, production_shifts
from app import production_workflow_posting as posting, production_workflow_schema as schema
from app import production_workflow_store as store, production_workflow_upgrade as upgrade
from app.production_workflow_models import DocumentInput
from test_app import client
from test_production_accumulation import fixture
from workflow_v1 import V1_STATEMENTS, install_v1

WORKFLOW_TABLES = ('workflow_meta', 'workflow_articles', 'workflow_catalog_audit',
                   'workflow_documents', 'workflow_audit', 'workflow_movements')
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'migrate-workflow-v2.py'
DOWNGRADE_SCRIPT = ROOT / 'scripts' / 'downgrade-workflow-v1.py'


def document(kind, article_id, quantity, role, day='2026-09-19'):
    return DocumentInput.model_validate({'kind': kind, 'day': day,
                                         'lines': [{'article_id': article_id, 'role': role, 'quantity': quantity}]})


def populate(c, monkeypatch):
    """Articles plus receipt, shipment (cancelled with reversal) and production documents."""
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    day, _, schedule, _ = fixture(c)
    entry = production_entries.create(c, production_shifts.resolve(c, day, 1, schedule['id']), 1000,
                                      'web:fixture', 'web', 'existing-record-0001', operator_id=1)
    c.commit()
    c.execute('BEGIN IMMEDIATE')
    raw = inventory.save_article(c, 'RAW', 'Bahan', 'material', 'web:admin')
    fin = inventory.save_article(c, 'FIN', 'Pelet', 'product', 'web:admin')
    c.execute("UPDATE workflow_articles SET unit='kg',opening_quantity='50',grams_per_unit='1000'")
    receipt = store.create(c, document('receipt', raw['id'], '12.5', 'material'), 'web:admin', 'receipt-request-0001')
    posting.finalize(c, receipt['id'], 'web:admin', 1)
    shipment = store.create(c, document('shipment', fin['id'], '4', 'output'), 'web:admin', 'shipment-request-0001')
    posting.finalize(c, shipment['id'], 'web:admin', 1)
    posting.cancel(c, shipment['id'], 'web:admin', 2, 'Batal untuk uji migrasi')
    store.create(c, document('shipment', fin['id'], '1', 'output', '2026-09-20'), 'web:admin', 'draft-shipment-0001')
    produced = store.create(c, DocumentInput.model_validate({
        'kind': 'production', 'day': day, 'lines': [{'article_id': fin['id'], 'role': 'output', 'quantity': '1'}]}),
        'web:admin', 'production-request-0001')
    c.execute('UPDATE workflow_documents SET linked_entry_id=? WHERE id=?', (entry['id'], produced['id']))
    c.commit()


@pytest.fixture
def v1_storage(client, monkeypatch):
    with db.connect() as c:
        install_v1(c)
        populate(c, monkeypatch)
    return dump()


def dump():
    with db.connect() as c:
        return {name: [tuple(row) for row in c.execute(f'SELECT * FROM {name} ORDER BY rowid')]
                for name in (*WORKFLOW_TABLES, 'production_shift_entries')}


def normal(sql):
    return None if sql is None else re.sub(r'\s+', ' ', sql.replace('"', '')).strip()


def master(c):
    return [(r['type'], r['name'], r['tbl_name'], normal(r['sql'])) for r in c.execute(
        "SELECT * FROM sqlite_master WHERE tbl_name LIKE 'workflow_%' ORDER BY type,name")]


def migrate():
    with db.connect() as c:
        return upgrade.upgrade_to_v2(c)


def test_migration_keeps_every_row_and_matches_a_fresh_v2_install(v1_storage, tmp_path):
    assert v1_storage['workflow_meta'] == [(1, 1)] and len(v1_storage['workflow_documents']) == 4
    assert any(row[-2] is not None for row in v1_storage['workflow_movements'])  # reversal rows exist

    assert migrate() is True

    after = dump()
    assert after['workflow_meta'] == [(1, 2)]
    assert {k: v for k, v in after.items() if k != 'workflow_meta'} == {k: v for k, v in v1_storage.items() if k != 'workflow_meta'}
    with db.connect() as c:
        assert c.execute('PRAGMA foreign_key_check').fetchall() == []
        assert c.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert schema.ready(c) and schema.adjustments_ready(c)
        migrated = master(c)
        children = {r['name']: normal(r['sql']) for r in c.execute(
            "SELECT name,sql FROM sqlite_master WHERE name IN ('workflow_audit','workflow_movements')")}
    assert all('REFERENCES workflow_documents(id)' in sql for sql in children.values())
    fresh = sqlite3.connect(tmp_path / 'fresh.sqlite3')
    fresh.row_factory = sqlite3.Row
    schema.install(fresh)
    assert migrated == master(fresh)
    fresh.close()


def test_migrated_table_accepts_adjustments_but_keeps_other_constraints(v1_storage):
    migrate()
    columns = '(kind,day,status,payload,reported_by,actor,request_key,fingerprint,created,updated)'
    row = ('2026-09-19', 'posted', '{}', 'gudang:admin-gudang', 'gudang:admin-gudang', 'gudang:key-000000001', 'f', 1, 1)
    with db.connect() as c:
        c.execute(f"INSERT INTO workflow_documents{columns} VALUES ('adjustment',?,?,?,?,?,?,?,?,?)", row)
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(f"INSERT INTO workflow_documents{columns} VALUES ('anything',?,?,?,?,?,?,?,?,?)", row[:5] + ('gudang:other-key-0001',) + row[6:])
        with pytest.raises(sqlite3.IntegrityError):  # UNIQUE(reported_by,request_key)
            c.execute(f"INSERT INTO workflow_documents{columns} VALUES ('adjustment',?,?,?,?,?,?,?,?,?)", row)
        linked = c.execute('SELECT linked_entry_id FROM workflow_documents WHERE linked_entry_id IS NOT NULL').fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError):  # UNIQUE(linked_entry_id)
            c.execute(f"INSERT INTO workflow_documents{columns[:-1]},linked_entry_id) VALUES ('receipt',?,?,?,?,?,?,?,?,?,?)",
                      ('2026-09-19', 'draft', '{}', 'web:x', 'web:x', 'unique-link-000001', 'f', 1, 1, linked))
        with pytest.raises(sqlite3.IntegrityError):  # foreign keys are enforced again afterwards
            c.execute(f"INSERT INTO workflow_audit(document_id,version,actor,reason,after_value,created) VALUES (9999,1,'a','b','{{}}',1)")
        assert c.execute('PRAGMA foreign_keys').fetchone()[0] == 1


def test_migration_is_idempotent(v1_storage):
    assert migrate() is True
    first = dump()
    assert migrate() is False
    assert dump() == first


@pytest.mark.parametrize('step', ['copy_documents', 'swap_documents', 'restore_index', 'stamp_version', 'verify_integrity'])
def test_failure_after_each_step_leaves_v1_untouched(v1_storage, monkeypatch, step):
    original = getattr(upgrade, step)

    def fail_after(c, **bound):
        original(c, **bound)
        raise RuntimeError('simulated crash')

    with db.connect() as c:
        before = master(c)
    with monkeypatch.context() as patch:
        patch.setattr(upgrade, step, fail_after)
        with db.connect() as c:
            with pytest.raises(RuntimeError, match='simulated'):
                upgrade.upgrade_to_v2(c)
            assert c.in_transaction is False and c.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    assert dump() == v1_storage
    with db.connect() as c:
        assert master(c) == before and not schema.adjustments_ready(c) and schema.ready(c)
    assert migrate() is True


def test_existing_foreign_key_violation_rolls_the_migration_back(v1_storage):
    with db.connect() as c:
        c.execute('PRAGMA foreign_keys=OFF')
        c.execute("UPDATE workflow_documents SET linked_entry_id=999999 WHERE linked_entry_id IS NOT NULL")
        c.commit()
    broken = dump()
    with db.connect() as c:
        with pytest.raises(ValueError, match='foreign key'):
            upgrade.upgrade_to_v2(c)
    assert dump() == broken
    with db.connect() as c:
        assert c.execute('SELECT version FROM workflow_meta').fetchone()[0] == 1


def test_refuses_unknown_version_incomplete_tables_leftovers_and_open_transactions(v1_storage):
    with db.connect() as c:
        c.execute('UPDATE workflow_meta SET version=99')
        c.commit()
        with pytest.raises(ValueError, match='Versi'):
            upgrade.upgrade_to_v2(c)
        c.execute('UPDATE workflow_meta SET version=1')
        c.execute('CREATE TABLE workflow_documents_new (id INTEGER)')
        c.commit()
        with pytest.raises(ValueError, match='sisa'):
            upgrade.upgrade_to_v2(c)
        c.execute('DROP TABLE workflow_documents_new')
        c.execute('BEGIN IMMEDIATE')
        with pytest.raises(ValueError, match='transaksi'):
            upgrade.upgrade_to_v2(c)
        c.execute('ROLLBACK')
    assert dump() == v1_storage


def test_refuses_incomplete_workflow_tables(client):
    with db.connect() as c:
        install_v1(c)
        c.execute('DROP TABLE workflow_movements')
        c.commit()
        with pytest.raises(ValueError, match='Versi'):
            upgrade.upgrade_to_v2(c)


def test_install_never_alters_existing_v1_storage_but_new_storage_is_v2(client):
    with db.connect() as c:
        install_v1(c)
        before = master(c)
        schema.install(c)
        schema.install(c)
        assert master(c) == before
        assert c.execute('SELECT version FROM workflow_meta').fetchone()[0] == 1
        assert schema.ready(c) and not schema.adjustments_ready(c)
    with db.connect() as c:
        c.execute('DROP TABLE workflow_movements')
        c.execute('DROP TABLE workflow_audit')
        c.execute('DROP TABLE workflow_documents')
        c.execute('DROP TABLE workflow_catalog_audit')
        c.execute('DROP TABLE workflow_articles')
        c.execute('DROP TABLE workflow_meta')
        schema.install(c)
        assert c.execute('SELECT version FROM workflow_meta').fetchone()[0] == 2
        assert schema.ready(c) and schema.adjustments_ready(c)


def test_migration_script_runs_against_the_configured_database(v1_storage, capsys):
    spec = importlib.util.spec_from_file_location('migrate_workflow_v2', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.main()
    module.main()
    assert capsys.readouterr().out.splitlines() == [
        'workflow storage migrated to v2', 'workflow storage already v2; nothing changed']


ADJUSTMENT_COLUMNS = '(kind,day,status,payload,reported_by,actor,request_key,fingerprint,created,updated)'


def migrate_down():
    with db.connect() as c:
        return upgrade.downgrade_to_v1(c)


def add_adjustment(request_key='gudang:key-000000001'):
    row = ('2026-09-19', 'posted', '{}', 'gudang:admin-gudang', 'gudang:admin-gudang', request_key, 'f', 1, 1)
    with db.connect() as c:
        c.execute(f"INSERT INTO workflow_documents{ADJUSTMENT_COLUMNS} VALUES ('adjustment',?,?,?,?,?,?,?,?,?)", row)


def test_v2_ddl_is_unchanged_and_the_v1_ddl_matches_the_literal_v1_statement():
    v2 = schema.documents_sql('workflow_documents', 'IF NOT EXISTS ')
    assert "CHECK(kind IN ('receipt','production','shipment','adjustment'))" in v2
    v1 = schema.documents_sql('workflow_documents', 'IF NOT EXISTS ', schema.LEGACY_DOCUMENT_KINDS)
    literal_v1 = next(s for s in V1_STATEMENTS if 'CREATE TABLE IF NOT EXISTS workflow_documents' in s)
    assert v1 == literal_v1
    # The pre-change v2 DDL is the literal v1 DDL with only the kinds list extended.
    assert v2 == literal_v1.replace("'production','shipment')", "'production','shipment','adjustment')")
    assert v2 != literal_v1


def test_upgrade_then_downgrade_restores_the_exact_v1_schema_and_data(v1_storage):
    with db.connect() as c:
        original = master(c)
    assert migrate() is True
    assert migrate_down() is True

    assert dump() == v1_storage
    with db.connect() as c:
        assert master(c) == original
        assert c.execute('PRAGMA foreign_key_check').fetchall() == []
        assert c.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert c.execute('PRAGMA foreign_keys').fetchone()[0] == 1
        assert schema.ready(c) and not schema.adjustments_ready(c)
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(f"INSERT INTO workflow_documents{ADJUSTMENT_COLUMNS} VALUES ('adjustment','2026-09-19','posted','{{}}','a','a','k','f',1,1)")
    assert migrate() is True  # and the upgrade still works afterwards


def test_downgrade_is_refused_while_any_adjustment_exists_and_changes_nothing(v1_storage):
    migrate()
    add_adjustment('gudang:key-000000001')
    add_adjustment('gudang:key-000000002')
    before = dump()
    with db.connect() as c:
        original = master(c)
        with pytest.raises(ValueError, match=r'2 dokumen penyesuaian.*kode lama tidak bisa membaca'):
            upgrade.downgrade_to_v1(c)
        assert c.in_transaction is False and c.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    assert dump() == before
    with db.connect() as c:
        assert master(c) == original and schema.adjustments_ready(c)
        assert c.execute("SELECT COUNT(*) FROM workflow_documents WHERE kind='adjustment'").fetchone()[0] == 2


def test_downgrade_is_idempotent_on_v1(v1_storage):
    assert migrate_down() is False
    assert dump() == v1_storage
    migrate()
    assert migrate_down() is True
    assert migrate_down() is False
    assert dump() == v1_storage


@pytest.mark.parametrize('step', ['copy_documents', 'swap_documents', 'restore_index', 'stamp_version', 'verify_integrity'])
def test_downgrade_failure_after_each_step_leaves_v2_untouched(v1_storage, monkeypatch, step):
    migrate()
    before = dump()
    original = getattr(upgrade, step)

    def fail_after(c, **bound):
        original(c, **bound)
        raise RuntimeError('simulated crash')

    with db.connect() as c:
        schema_before = master(c)
    with monkeypatch.context() as patch:
        patch.setattr(upgrade, step, fail_after)
        with db.connect() as c:
            with pytest.raises(RuntimeError, match='simulated'):
                upgrade.downgrade_to_v1(c)
            assert c.in_transaction is False and c.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    assert dump() == before
    with db.connect() as c:
        assert master(c) == schema_before and schema.adjustments_ready(c)
    assert migrate_down() is True


def test_downgrade_refuses_open_transactions_unknown_versions_and_leftovers(v1_storage):
    migrate()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        with pytest.raises(ValueError, match='transaksi'):
            upgrade.downgrade_to_v1(c)
        c.execute('ROLLBACK')
        c.execute('UPDATE workflow_meta SET version=99')
        c.commit()
        with pytest.raises(ValueError, match='Versi'):
            upgrade.downgrade_to_v1(c)
        c.execute('UPDATE workflow_meta SET version=2')
        c.execute('CREATE TABLE workflow_documents_new (id INTEGER)')
        c.commit()
        with pytest.raises(ValueError, match='sisa'):
            upgrade.downgrade_to_v1(c)


def run_cli(script, data_dir, spy=None):
    """Runs a script in a real subprocess against data_dir; spy prints foreign_keys after the named upgrade call."""
    env = {**os.environ, 'DATA_DIR': str(data_dir)}
    if spy is None:
        command, cwd = [sys.executable, str(script)], data_dir
    else:
        command, cwd = [sys.executable, '-c', SPY, str(script), spy], ROOT
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=60)


SPY = """
import runpy, sys
from app import production_workflow_upgrade as upgrade
script, name = sys.argv[1], sys.argv[2]
original = getattr(upgrade, name)
def spy(c):
    result = original(c)
    print('foreign_keys_after=%d' % c.execute('PRAGMA foreign_keys').fetchone()[0])
    return result
setattr(upgrade, name, spy)
sys.argv = [script]
runpy.run_path(script, run_name='__main__')
"""


def test_migrate_script_end_to_end_survives_foreign_keys_on_and_restores_them(v1_storage, tmp_path):
    first = run_cli(SCRIPT, tmp_path, spy='upgrade_to_v2')
    assert first.returncode == 0, first.stderr
    assert first.stdout.splitlines() == ['foreign_keys_after=1', 'workflow storage migrated to v2']
    assert {k: v for k, v in dump().items() if k != 'workflow_meta'} == {k: v for k, v in v1_storage.items() if k != 'workflow_meta'}
    again = run_cli(SCRIPT, tmp_path)
    assert (again.returncode, again.stdout.strip()) == (0, 'workflow storage already v2; nothing changed')
    with db.connect() as c:
        assert schema.adjustments_ready(c) and c.execute('PRAGMA foreign_key_check').fetchall() == []


def test_downgrade_script_end_to_end_round_trips_and_is_idempotent(v1_storage, tmp_path):
    assert migrate() is True
    first = run_cli(DOWNGRADE_SCRIPT, tmp_path, spy='downgrade_to_v1')
    assert first.returncode == 0, first.stderr
    assert first.stdout.splitlines() == ['foreign_keys_after=1', 'workflow storage downgraded to v1']
    assert dump() == v1_storage
    again = run_cli(DOWNGRADE_SCRIPT, tmp_path)
    assert (again.returncode, again.stdout.strip()) == (0, 'workflow storage already v1; nothing changed')
    assert dump() == v1_storage


def test_downgrade_script_exits_non_zero_and_keeps_v2_when_adjustments_exist(v1_storage, tmp_path):
    migrate()
    add_adjustment()
    before = dump()
    result = run_cli(DOWNGRADE_SCRIPT, tmp_path)
    assert result.returncode != 0 and result.stdout == ''
    assert 'Downgrade dibatalkan' in result.stderr and '1 dokumen penyesuaian' in result.stderr
    assert 'Traceback' not in result.stderr
    assert dump() == before
    with db.connect() as c:
        assert schema.adjustments_ready(c)
