"""Failure guards for explicit schema/storage activation and precise units."""
from decimal import Decimal
import pytest
from app import db
from app.production_quantities import Quantity
from test_app import client
from test_production_workflow_store import ledger, mod, article, create, body, ready


def test_explicit_schema_preserves_every_existing_table(client):
    from test_production_accumulation import fixture
    from app import production_entries, production_shifts
    with db.connect() as c:
        day, _, schedule, _ = fixture(c)
        period = production_shifts.resolve(c, day, 1, schedule['id'])
        production_entries.create(c, period, 1000, 'web:fixture', 'web', 'existing-record-0001', operator_id=1)
        names = tuple(r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
        before = {name: [tuple(row) for row in c.execute('SELECT * FROM ' + name)] for name in names}
        mod('workflow_schema').install(c); mod('workflow_schema').install(c)
        assert {name: [tuple(row) for row in c.execute('SELECT * FROM ' + name)] for name in names} == before
        assert not c.execute('PRAGMA foreign_key_check').fetchall()
        assert c.execute('PRAGMA quick_check').fetchone()[0] == 'ok'


def test_schema_version_mismatch_preserves_existing_data(ledger):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE'); article(c)
        c.execute('UPDATE workflow_meta SET version=99')
        with pytest.raises(ValueError, match='Versi'):
            mod('workflow_schema').install(c)
        assert c.execute('SELECT version FROM workflow_meta').fetchone()[0] == 99
        assert c.execute('SELECT COUNT(*) FROM workflow_articles').fetchone()[0] == 1
        assert not mod('workflow_schema').ready(c)


@pytest.mark.parametrize(('amount','unit'), [(Decimal('-1'),'kg'), (Decimal('NaN'),'kg'), (Decimal('1'),''), (1,'kg')])
def test_quantity_constructor_refuses_invalid_states(amount,unit):
    with pytest.raises(ValueError):
        Quantity(amount,unit)


@pytest.mark.parametrize('factor',[Decimal(0),Decimal('-1'),Decimal('NaN')])
def test_invalid_mass_conversion_factor(factor):
    with pytest.raises(ValueError):
        Quantity(Decimal(1),'unit').grams(factor)


def test_document_validation_guards(ledger):
    with db.connect() as c:
        with pytest.raises(ValueError, match='Transaksi'):
            article(c)
        c.execute('BEGIN IMMEDIATE'); article(c)
        for identity in (True, 0, 2):
            with pytest.raises(ValueError):mod('inventory').article(c,identity)
        for change in ({'code':'bad code'}, {'name':''}, {'kind':'x'}):
            args={'code':'NEW','name':'New','kind':'material',**change}
            with pytest.raises(ValueError):mod('inventory').save_article(c,**args,actor='web:admin')
        a=mod('inventory').article(c,1)
        with pytest.raises(ValueError):mod('inventory').save_article(c,'MAT','M','material','web:admin',a['id'],99)
        with pytest.raises(ValueError):mod('inventory').save_article(c,'OTHER','M','material','web:admin',a['id'],1)
        r=create(c)
        for identity in (False, 999):
            with pytest.raises(ValueError):mod('workflow_store').get(c,identity)
        with pytest.raises(ValueError):create(c,key='short')
        with pytest.raises(ValueError):mod('workflow_store').revise(c,r['id'],body(),'web:admin',1,'')
        with pytest.raises(ValueError):mod('workflow_store').audit(c,r['id'],0)
        for kwargs in ({'kind':'bad'},{'limit':0},{'start_day':'2026-9-1'},{'start_day':'2026-09-19','end_day':'2026-09-18'}):
            with pytest.raises(ValueError):mod('workflow_store').listing(c,**kwargs)


def test_stale_unit_and_unknown_opening_remain_drafts(ledger,monkeypatch):
    monkeypatch.setenv('SHELLY_WORKFLOW_POSTING','true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');article(c);r=create(c)
        ready(c,1)
        with pytest.raises(ValueError,match='Satuan'):mod('workflow_posting').finalize(c,r['id'],'web:admin',1)
        r=mod('workflow_store').revise(c,r['id'],body(),'web:admin',1,'Satuan telah ditinjau')
        c.execute('UPDATE workflow_articles SET opening_quantity=NULL WHERE id=1')
        with pytest.raises(ValueError,match='Saldo'):mod('workflow_posting').finalize(c,r['id'],'web:admin',2)
        c.execute('UPDATE workflow_articles SET version=2 WHERE id=1')
        with pytest.raises(ValueError,match='berubah'):mod('workflow_posting').finalize(c,r['id'],'web:admin',2)
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0]==0
