"""Shift-only presentation is a projection, never a data conversion/deletion."""
import csv
from datetime import datetime
import io
from pathlib import Path

from app import db, production, production_shifts as shifts
from app.energy import TZ
from test_app import client, login
from test_production import seed, yesterday_start


def test_production_page_has_no_view_selector_or_hourly_fallback():
    root=Path(__file__).resolve().parents[1]
    html=(root/'app/static/index.html').read_text().split('id="page-production"',1)[1].split('</section>',1)[0]
    script=(root/'app/static/production.js').read_text()
    assert 'id="production-view"' not in html
    assert 'Detail listrik / histori per jam' not in html+script
    assert 'length:24' not in script
    assert "$('production-view')" not in script
    assert "view: 'shift'" in script
    assert 'Hasil produk jadi dan biaya listrik pabrik, per shift.' in (root/'app/static/app.js').read_text()


def test_no_schedule_shift_view_empty_while_legacy_survives(client):
    start=yesterday_start();day=datetime.fromtimestamp(start,TZ).date().isoformat()
    with db.connect() as c:
        seed(c,start)
        original=production.save_record(c,start,1000000,'legacy','web',operator_id=1)
    login(client,'viewer')
    for path in ('report','export'):
        response=client.get(f'/shelly/api/production/{path}?day={day}&view=shift')
        assert response.status_code==200
        if path=='report':
            data=response.json()
            assert data['rows']==[] and data['summary']['reported_periods']==0
            assert data['summary']['missing_periods']==0 and data['summary']['rp_per_kg'] is None
        else:
            assert list(csv.DictReader(io.StringIO(response.text.lstrip('\ufeff'))))==[]
    legacy=client.get(f'/shelly/api/production/report?day={day}&view=hourly').json()
    default=client.get(f'/shelly/api/production/report?day={day}').json()
    assert legacy['summary']['kg']==default['summary']['kg']==1000
    with db.connect() as c:
        assert dict(c.execute('SELECT * FROM production_hours').fetchone())==original
        assert c.execute('SELECT COUNT(*) FROM production_shift_schedules').fetchone()[0]==0


def test_mixed_day_shift_totals_csv_do_not_include_legacy_and_zero_is_report(client):
    base=yesterday_start()-86400;day=datetime.fromtimestamp(base,TZ).date().isoformat()
    with db.connect() as c:
        cfg=seed(c,base,10,1000)
        production.save_record(c,base,1000000,'legacy','web',operator_id=1)
        s=shifts.create_schedule(c,day,'07:00',2,'admin',0,base)
        start=base+7*3600
        c.execute('INSERT INTO energy_intervals VALUES (?,?,?,?)',('meter1',start,start+86400,240))
        p=shifts.resolve(c,day,1,s['id'],base+2*86400)
        shifts.save(c,p,0,'shift','web',operator_id=1,now=base+2*86400)
    login(client)
    data=client.get(f'/shelly/api/production/report?day={day}&view=shift').json()
    assert len(data['rows'])==2 and all(r['kind']=='shift' for r in data['rows'])
    assert data['summary']['kg']==0 and data['summary']['kwh']==120
    assert data['summary']['reported_periods']==1 and data['summary']['missing_periods']==1
    assert data['summary']['rp_per_kg'] is None and data['rows'][0]['kg_per_kwh']==0
    rows=list(csv.DictReader(io.StringIO(client.get(f'/shelly/api/production/export?day={day}&view=shift').text.lstrip('\ufeff'))))
    assert len(rows)==2 and all(r['jenis_periode']=='shift' for r in rows)
    auto=client.get(f'/shelly/api/production/report?day={day}&view=auto').json()
    assert auto['summary']['kg']==1000 and any(r['kind']=='hourly' for r in auto['rows'])
    range_data=client.get(f'/shelly/api/production/report?day={day}&days=2&view=shift').json()
    assert len(range_data['rows'])==4 and all(r['kind']=='shift' for r in range_data['rows'])


def test_shift_view_before_first_effective_date_has_no_fake_hours(client):
    base=yesterday_start();day=datetime.fromtimestamp(base,TZ).date().isoformat()
    later=datetime.fromtimestamp(base+86400,TZ).date().isoformat()
    with db.connect() as c:
        seed(c,base)
        shifts.create_schedule(c,later,'06:30',2,'admin',0,base)
    login(client)
    data=client.get(f'/shelly/api/production/report?day={day}&view=shift').json()
    assert data['rows']==[] and data['summary']['missing_periods']==0
