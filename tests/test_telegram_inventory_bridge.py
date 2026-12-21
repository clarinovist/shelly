"""Explicit Telegram link and dated opening balances, disposable SQLite only."""
import pytest
from app import db, production_entries as entries, production_goods as goods
from app import production_workflow_store as store, production_workflow_posting as posting
from app import production_inventory as inventory
from test_app import client, login
from test_production_workflow_store import ledger
from test_production_accumulation import fixture


def modules():
    from app import production_inventory_sources as sources, production_openings as openings
    return sources, openings


def setup(c, include_raw=True):
    day, _, schedule, cfg = fixture(c)
    product = goods.save(c, None, 'Bridge product', 'product', 'web:admin', unit='kg')
    raw = goods.save(c, None, 'Bridge raw', 'material', 'web:admin', unit='kg') if include_raw else None
    from app import production_shifts
    period = production_shifts.resolve(c, day, 1, schedule['id'])
    entry = entries.create(c, period, 8000, 'telegram:123 (Reporter)', 'telegram', 'telegram-source-001', operator_id=1,
                           items=[{'item_id': product['production_item_id'], 'grams': 8000}])
    return day, product, raw, entry, cfg


def body(day, product, raw, entry, **kwargs):
    return {'kind':'production','day':day,'operator_id':entry['operator_id'], 'schedule_id':entry['schedule_id'],
            'shift_number':entry['shift_number'], 'source_entry_id':entry['id'], 'source_entry_version':entry['version'],
            'lines':[{'article_id':product['id'],'role':'output','quantity':'8','unit':'kg'}] +
                    ([{'article_id':raw['id'],'role':'material','quantity':'10','unit':'kg'}] if raw else []), 'afal_kg':'1', **kwargs}


def opening(c, day, product, raw):
    _, op=modules();op.install(c)
    for a,amount in [(product,'0'),(raw,'100')]:
        op.save(c,a['id'],a['version'],day,amount,'web:admin','Stok fisik awal')


def test_source_get_read_only_and_link_is_explicit(ledger):
    sources,_=modules()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c)
        before=c.total_changes
        data=sources.listing(c,start_day=day,end_day=day)
        assert data['total']==1 and data['rows'][0]['entry']['id']==entry['id']
        assert data['rows'][0]['outputs'][0]['quantity']=='8'
        assert c.total_changes==before
        row=store.create(c,body(day,product,raw,entry),'web:admin','bridge-request-0001')
        assert row['linked_entry_id']==entry['id']
        assert row['payload']['source_entry_id']==entry['id']
        assert store.create(c,body(day,product,raw,entry),'web:admin','bridge-request-0001')['id']==row['id']
        with pytest.raises(ValueError,match='terhubung'):
            store.create(c,body(day,product,raw,entry),'web:admin','bridge-request-0002')
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==1
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0]==0


def test_new_production_input_automatically_updates_finished_goods_stock(ledger, monkeypatch):
    _, op = modules()
    monkeypatch.setenv('SHELLY_PRODUCTION_STOCK_AUTO', 'false')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        day, product, raw, entry, _ = setup(c, include_raw=False)
        monkeypatch.setenv('SHELLY_PRODUCTION_STOCK_AUTO', 'true')
        # setup created the entry before opening stock existed, so it remains an
        # explicit legacy source. New inputs after the opening are auto-posted.
        op.install(c)
        op.save(c, product['id'], product['version'], day, '0', 'web:admin', 'Stok fisik awal')
        from app import production_shifts
        period = production_shifts.resolve(c, day, 1, entry['schedule_id'])
        current = entries.create(c, period, 2500, 'web:admin', 'web', 'automatic-stock-0001',
                                 operator_id=1, items=[{'item_id': product['production_item_id'], 'grams': 2500}])
        document = c.execute('SELECT id,status,linked_entry_id FROM workflow_documents WHERE linked_entry_id=?',
                             (current['id'],)).fetchone()
        assert dict(document) == {'id': 1, 'status': 'posted', 'linked_entry_id': current['id']}
        assert inventory.balances(c)[0]['balance'] == '2.5'
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 1
        assert entries.create(c, period, 2500, 'web:admin', 'web', 'automatic-stock-0001',
                              operator_id=1, items=[{'item_id': product['production_item_id'], 'grams': 2500}])['id'] == current['id']
        assert inventory.balances(c)[0]['balance'] == '2.5'
        assert c.execute('SELECT COUNT(*) FROM workflow_documents').fetchone()[0] == 1

        # A pre-activation entry stays untouched when its old request is retried.
        assert entries.create(c, period, 8000, 'telegram:123 (Reporter)', 'telegram', 'telegram-source-001',
                              operator_id=1, items=[{'item_id': product['production_item_id'], 'grams': 8000}])['id'] == entry['id']
        assert inventory.balances(c)[0]['balance'] == '2.5'
        assert c.execute('SELECT COUNT(*) FROM workflow_documents').fetchone()[0] == 1


def test_automatic_stock_fails_closed_and_correction_replaces_receipt(ledger, monkeypatch):
    _, op = modules()
    monkeypatch.setenv('SHELLY_PRODUCTION_STOCK_AUTO', 'false')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        day, product, raw, entry, _ = setup(c, include_raw=False)
        monkeypatch.setenv('SHELLY_PRODUCTION_STOCK_AUTO', 'true')
        from app import production_shifts
        period = production_shifts.resolve(c, day, 1, entry['schedule_id'])
        with pytest.raises(entries.Error, match='Saldo awal'):
            entries.create(c, period, 3000, 'web:admin', 'web', 'automatic-stock-missing-opening',
                           operator_id=1, items=[{'item_id': product['production_item_id'], 'grams': 3000}])
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 1
        assert c.execute('SELECT COUNT(*) FROM production_entry_audit').fetchone()[0] == 1
        assert c.execute('SELECT COUNT(*) FROM workflow_documents').fetchone()[0] == 0

        op.install(c)
        op.save(c, product['id'], product['version'], day, '0', 'web:admin', 'Stok fisik awal')
        current = entries.create(c, period, 3000, 'web:admin', 'web', 'automatic-stock-correction',
                                 operator_id=1, items=[{'item_id': product['production_item_id'], 'grams': 3000}])
        corrected = entries.revise(c, current['id'], 2000, 'web:admin', current['version'],
                                   'Koreksi hasil timbang', items=[{'item_id': product['production_item_id'], 'grams': 2000}])
        assert corrected['version'] == 2 and inventory.balances(c)[0]['balance'] == '2'
        documents = c.execute('SELECT status,linked_entry_id FROM workflow_documents ORDER BY id').fetchall()
        assert [tuple(row) for row in documents] == [('cancelled', None), ('posted', current['id'])]
        entries.revise(c, corrected['id'], None, 'web:admin', corrected['version'], 'Batalkan hasil produksi', cancel=True)
        assert inventory.balances(c)[0]['balance'] == '0'


def test_source_output_only_draft_revision_posting_and_cancel(ledger, monkeypatch):
    sources, op = modules()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        day, product, raw, entry, cfg = setup(c, include_raw=False)
        assert [r['kind'] for r in inventory.articles(c)] == ['product']
        op.install(c)
        op.save(c, product['id'], product['version'], day, '0', 'web:admin', 'Stok fisik awal')
        assert sources.listing(c)['rows'][0]['can_link']
        value = body(day, product, raw, entry, afal_kg=None)
        row = store.create(c, value, 'web:admin', 'output-only-source-001')
        assert store.get(c, row['id']) == row and row['status'] == 'draft'
        assert row['linked_entry_id'] == entry['id']
        assert [line['role'] for line in row['payload']['lines']] == ['output']
        revised = store.revise(c, row['id'], {**value, 'notes': 'Hasil Telegram saja'}, 'web:admin', 1, 'Koreksi catatan')
        assert revised['version'] == 2 and revised['payload']['lines'] == row['payload']['lines']
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 0
        with pytest.raises(ValueError, match='belum diaktifkan'):
            posting.finalize(c, row['id'], 'web:admin', 2)
        monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')  # Temporary test DB only.
        posted = posting.finalize(c, row['id'], 'web:admin', 2)
        assert posted['status'] == 'posted' and posted['linked_entry_id'] == entry['id']
        assert [tuple(r) for r in c.execute('SELECT article_id,quantity,unit FROM workflow_movements')] == [(product['id'], '8', 'kg')]
        assert inventory.balances(c)[0]['balance'] == '8'
        assert entries.get(c, entry['id']) == entry
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 1
        from app import production_shifts
        report = production_shifts.report(c, day, cfg, include_legacy=False)['rows'][0]
        assert report['kg'] == 8 and report['kwh'] == 80
        posting.cancel(c, row['id'], 'web:admin', 3, 'Batal stok bukan laporan')
        assert inventory.balances(c)[0]['balance'] == '0'
        assert entries.get(c, entry['id']) == entry


@pytest.mark.parametrize('material_role', ['material', 'additional'])
def test_post_linked_once_and_cancel_stock_not_report(ledger,monkeypatch,material_role):
    _,op=modules();monkeypatch.setenv('SHELLY_WORKFLOW_POSTING','true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,cfg=setup(c);opening(c,day,product,raw)
        value=body(day,product,raw,entry);value['lines'][1]['role']=material_role
        row=store.create(c,value,'web:admin','bridge-post-0001')
        before=entries.get(c,entry['id'])
        posted=posting.finalize(c,row['id'],'web:admin',1)
        assert posted['linked_entry_id']==entry['id'] and entries.get(c,entry['id'])==before
        assert {r['id']:r['balance'] for r in inventory.balances(c)}=={product['id']:'8',raw['id']:'90'}
        assert dict(c.execute('SELECT article_id,quantity FROM workflow_movements'))=={product['id']:'8',raw['id']:'-10'}
        from app import production_shifts
        report=production_shifts.report(c,day,cfg,include_legacy=False)['rows'][0]
        assert report['kg']==8 and report['kwh']==80
        with pytest.raises(entries.Error):entries.revise(c,entry['id'],7000,'web:admin',1,'Must be blocked',items=[{'item_id':product['production_item_id'],'grams':7000}])
        cancelled=posting.cancel(c,row['id'],'web:admin',2,'Batal stok dahulu')
        assert cancelled['linked_entry_id'] is None and cancelled['payload']['source_entry_id']==entry['id']
        assert entries.get(c,entry['id'])==before
        corrected=entries.revise(c,entry['id'],7000,'web:admin',1,'Koreksi hasil timbang',items=[{'item_id':product['production_item_id'],'grams':7000}])
        value=body(day,product,raw,corrected);value['lines'][0]['quantity']='7'
        second=store.create(c,value,'web:admin','bridge-relink-0001')
        posting.finalize(c,second['id'],'web:admin',1)
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==1


def test_running_source_can_link_draft_but_posting_waits_for_end(ledger, monkeypatch):
    from app import production_shifts as shifts
    modules(); monkeypatch.setenv('SHELLY_WORKFLOW_POSTING', 'true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE'); day, product, raw, entry, _ = setup(c)
        opening(c, day, product, raw)
        monkeypatch.setattr(shifts.time, 'time', lambda: entry['start']+1)
        row = store.create(c, body(day, product, raw, entry), 'web:admin', 'running-source-0001')
        before = inventory.balances(c)
        with pytest.raises(entries.Error, match='selesai'):
            posting.finalize(c, row['id'], 'web:admin', 1)
        assert store.get(c, row['id'])['status'] == 'draft'
        assert inventory.balances(c) == before
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0] == 0
        assert entries.get(c, entry['id']) == entry
        monkeypatch.setattr(shifts.time, 'time', lambda: entry['period_end'])
        assert posting.finalize(c, row['id'], 'web:admin', 1)['status'] == 'posted'
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 1


def test_stale_source_blocks_post_and_no_overwrite(ledger,monkeypatch):
    modules();monkeypatch.setenv('SHELLY_WORKFLOW_POSTING','true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c);opening(c,day,product,raw)
        row=store.create(c,body(day,product,raw,entry),'web:admin','bridge-stale-0001')
        entries.revise(c,entry['id'],7000,'web:admin',1,'Koreksi saat draf',items=[{'item_id':product['production_item_id'],'grams':7000}])
        with pytest.raises(ValueError,match='berubah'):posting.finalize(c,row['id'],'web:admin',1)
        assert store.get(c,row['id'])['payload']['lines'][0]['quantity']=='8'
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0]==0
        with pytest.raises(ValueError):store.revise(c,row['id'],body(day,product,raw,entry,source_entry_id=None,source_entry_version=None),'web:admin',1,'Lepaskan ilegal')
        posting.cancel(c,row['id'],'web:admin',1,'Batalkan draf basi')
        assert entries.get(c,entry['id'])['status']=='active'


@pytest.mark.parametrize('include_raw', [True, False])
def test_tampered_source_rejected_and_web_production_source_linked(ledger, include_raw):
    sources, _ = modules()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c, include_raw=include_raw)
        for change in [{'source_entry_version':99},{'day':'2000-01-01'},{'operator_id':99},{'schedule_id':99},{'shift_number':2}]:
            with pytest.raises(ValueError):store.create(c,{**body(day,product,raw,entry),**change},'web:admin','bad-source-request')
        value=body(day,product,raw,entry);value['lines'][0]['quantity']='9'
        with pytest.raises(ValueError):store.create(c,value,'web:admin','bad-output-request')

        from app import production_shifts
        period = production_shifts.resolve(c, day, 1, entry['schedule_id'])
        web_entry = entries.create(c, period, 6000, 'web:admin', 'web', 'web-source-request-001', operator_id=1,
                                   items=[{'item_id':product['production_item_id'], 'grams':6000}])
        listed = sources.listing(c)
        assert listed['total'] == 2
        assert {row['entry']['reported_by'] for row in listed['rows']} == {'telegram:123 (Reporter)', 'web:admin'}
        web_value = body(day, product, raw, web_entry)
        web_value['lines'][0]['quantity'] = '6'
        linked = store.create(c, web_value, 'web:admin', 'linked-web-source-001')
        assert linked['linked_entry_id'] == web_entry['id']
        assert linked['payload']['source_snapshot']['reported_by'] == 'web:admin'
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0] == 2


def test_opening_explicit_date_zero_audit_guards(ledger):
    _,op=modules()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c)
        with pytest.raises(ValueError,match='disiapkan'):op.save(c,raw['id'],1,day,'100','web:admin','Stok awal nyata')
        op.install(c);op.install(c)
        result=op.save(c,raw['id'],1,day,'0','web:admin','Hasil stok opname')
        assert result['opening_quantity']=='0' and result['opening_day']==day
        assert inventory.balances(c)[1]['balance']=='0'
        assert op.history(c,raw['id'])['total']==1
        with pytest.raises(ValueError):op.save(c,raw['id'],1,day,'100','web:admin','Versi sudah basi')
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0]==0
        assert inventory.article(c,product['id'])['opening_quantity'] is None


def test_before_opening_date_and_reset_after_movement_rejected(ledger,monkeypatch):
    _,op=modules();monkeypatch.setenv('SHELLY_WORKFLOW_POSTING','true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c);opening(c,day,product,raw)
        receipt={'kind':'receipt','day':'2000-01-01','lines':[{'article_id':raw['id'],'role':'material','quantity':'1','unit':'kg'}]}
        row=store.create(c,receipt,'web:admin','before-opening-001')
        with pytest.raises(ValueError,match='saldo awal'):posting.finalize(c,row['id'],'web:admin',1)
        receipt['day']=day
        current=store.revise(c,row['id'],receipt,'web:admin',1,'Tanggal benar')
        posting.finalize(c,row['id'],'web:admin',current['version'])
        with pytest.raises(ValueError,match='mutasi'):op.save(c,raw['id'],2,day,'200','web:admin','Jangan reset ledger')


def test_bridge_and_opening_http_access(ledger,client,monkeypatch):
    _,op=modules();monkeypatch.setenv('SHELLY_WORKFLOW_ENABLED','true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c);op.install(c)
    base='/shelly/api/production/workflow'
    assert client.get(base+'/sources').status_code==401
    headers=login(client,'viewer');assert client.get(base+'/sources').status_code==200
    payload={'expected_version':1,'day':day,'quantity':'0','reason':'Stok fisik nyata'}
    assert client.put(base+f'/articles/{raw["id"]}/opening',json=payload,headers=headers).status_code==403
    headers=login(client)
    assert client.put(base+f'/articles/{raw["id"]}/opening',json=payload).status_code==403
    response=client.put(base+f'/articles/{raw["id"]}/opening',json=payload,headers=headers)
    assert response.status_code==200,response.text
    assert client.get(base+f'/articles/{raw["id"]}/opening-history').json()['total']==1
    assert client.get(base+'/sources?limit=0').status_code==422


def test_cancel_stock_failure_keeps_source_protected(ledger,monkeypatch):
    modules();monkeypatch.setenv('SHELLY_WORKFLOW_POSTING','true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c);opening(c,day,product,raw)
        row=store.create(c,body(day,product,raw,entry),'web:admin','consume-source-0001');posting.finalize(c,row['id'],'web:admin',1)
        outgoing=store.create(c,{'kind':'shipment','day':day,'lines':[{'article_id':product['id'],'role':'output','quantity':'1','unit':'kg'}]},'web:admin','consume-shipment-0001')
        posting.finalize(c,outgoing['id'],'web:admin',1)
        before=inventory.balances(c)
        with pytest.raises(ValueError,match='terpakai'):posting.cancel(c,row['id'],'web:admin',2,'Sudah terkirim')
        assert inventory.balances(c)==before and store.get(c,row['id'])['status']=='posted'
        with pytest.raises(entries.Error):entries.revise(c,entry['id'],None,'web:admin',1,'Batalkan sumber',cancel=True)
        assert entries.get(c,entry['id'])['status']=='active'


def test_multi_item_and_unmapped_sources_are_not_guessed(ledger):
    sources,_=modules()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c)
        second=goods.save(c,None,'Second output','product','web:admin',unit='kg')
        entry=entries.revise(c,entry['id'],10000,'web:admin',1,'Rincian multi item',items=[{'item_id':product['production_item_id'],'grams':8000},{'item_id':second['production_item_id'],'grams':2000}])
        assert len(sources.listing(c)['rows'][0]['outputs'])==2
        value=body(day,product,raw,entry)
        with pytest.raises(ValueError,match='Produk/jumlah'):store.create(c,value,'web:admin','missing-output-001')
        value['lines'].append({'article_id':second['id'],'role':'output','quantity':'2','unit':'kg'})
        row=store.create(c,value,'web:admin','multi-output-001')
        assert row['linked_entry_id']==entry['id']
        posting.cancel(c,row['id'],'web:admin',1,'Batal multi draf')
        c.execute('UPDATE workflow_articles SET unit=NULL,grams_per_unit=NULL WHERE id=?',(second['id'],))
        listing=sources.listing(c)
        assert not listing['rows'][0]['can_link'] and 'Lengkapi' in listing['rows'][0]['issue']
        with pytest.raises(ValueError):store.create(c,value,'web:admin','unmapped-output-001')


def test_source_cancel_and_client_without_link_fields_cannot_overwrite(ledger):
    modules()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c)
        row=store.create(c,body(day,product,raw,entry),'web:admin','older-client-0001')
        value=body(day,product,raw,entry);value.pop('source_entry_id');value.pop('source_entry_version')
        with pytest.raises(ValueError,match='Hubungan'):store.revise(c,row['id'],value,'web:admin',1,'Klien lama mencoba')
        entries.revise(c,entry['id'],None,'web:admin',1,'Batalkan sumber saat draf',cancel=True)
        with pytest.raises(ValueError,match='berubah'):store.revise(c,row['id'],body(day,product,raw,entry),'web:admin',1,'Sumber batal')
        posting.cancel(c,row['id'],'web:admin',1,'Batal stok karena sumber batal')
        assert entries.get(c,entry['id'])['status']=='cancelled'
        assert store.get(c,row['id'])['payload']['source_snapshot']['reported_by']==entry['reported_by']


def test_opening_invalid_and_audit_failure_atomic(ledger):
    _,op=modules()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c);op.install(c)
        for quantity,start in [('-1',day),('NaN',day),('1.1234567',day),('2','2999-01-01')]:
            with pytest.raises(ValueError):op.save(c,raw['id'],1,start,quantity,'web:admin','Stok valid diperlukan')
        assert inventory.article(c,raw['id'])['version']==1
        c.execute("CREATE TEMP TRIGGER fail_opening BEFORE INSERT ON workflow_catalog_audit BEGIN SELECT RAISE(ABORT,'audit failed'); END")
        import sqlite3
        with pytest.raises(sqlite3.IntegrityError):op.save(c,raw['id'],1,day,'100','web:admin','Audit harus atomic')
        assert inventory.article(c,raw['id'])['opening_quantity'] is None and op.day(c,raw['id']) is None


def test_duplicate_link_concurrent_is_one_document(ledger):
    from concurrent.futures import ThreadPoolExecutor
    modules()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c)
    def link(i):
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            try:return store.create(c,body(day,product,raw,entry),'web:admin',f'parallel-link-{i:04d}')['id']
            except ValueError:return None
    with ThreadPoolExecutor(max_workers=3) as pool:results=list(pool.map(link,range(3)))
    assert sum(r is not None for r in results)==1
    with db.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM workflow_documents').fetchone()[0]==1
        assert c.execute('SELECT COUNT(*) FROM production_shift_entries').fetchone()[0]==1


def test_opening_extension_not_created_by_get_or_initialize(ledger):
    sources,op=modules()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c)
        sources.listing(c);inventory.balances(c);op.history(c,raw['id'])
        assert not op.ready(c)
    db.initialize()
    with db.connect() as c:assert not op.ready(c)


def test_source_requires_opening_extension_even_if_old_balances_exist(ledger,monkeypatch):
    modules();monkeypatch.setenv('SHELLY_WORKFLOW_POSTING','true')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c)
        c.execute("UPDATE workflow_articles SET opening_quantity='100'")
        row=store.create(c,body(day,product,raw,entry),'web:admin','missing-dates-0001')
        with pytest.raises(ValueError,match='bertanggal'):posting.finalize(c,row['id'],'web:admin',1)
        assert c.execute('SELECT COUNT(*) FROM workflow_movements').fetchone()[0]==0


def test_source_query_page_filters_and_zero_output(ledger):
    sources,_=modules()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE');day,product,raw,entry,_=setup(c)
        from app import production_shifts
        period=production_shifts.resolve(c,day,1,entry['schedule_id'])
        for i in range(12):
            entries.create(c,period,0,'telegram:123 (Reporter)','telegram',f'zero-source-{i:04d}',operator_id=1,items=[{'item_id':product['production_item_id'],'grams':0}])
        data=sources.listing(c,start_day=day,end_day=day,limit=10,offset=10)
        assert data['total']==13 and len(data['rows'])==3
        assert sources.listing(c,shift_number=2)['total']==0
        assert sources.listing(c,start_day='2999-01-01')['total']==0
        with pytest.raises(ValueError):sources.listing(c,start_day=day,end_day='2000-01-01')
        zero=sources.listing(c)['rows'][0]
        assert zero['can_link'] and zero['outputs'][0]['quantity']=='0'
        assert c.execute('SELECT COUNT(*) FROM workflow_documents').fetchone()[0]==0
