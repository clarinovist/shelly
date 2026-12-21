"""Read-only pagination contracts and list-first layout regression checks."""
from datetime import datetime

import pytest
from test_app import client, login
from test_production_discovery import document
from app import db
from app.energy import TZ


def seed_alerts():
    stamp = datetime(2026,9,1,tzinfo=TZ).timestamp()
    with db.connect() as c:
        for i in range(125):
            c.execute('INSERT INTO alerts(device,kind,message,opened,resolved) VALUES (?,?,?,?,?)',
                      ('meter1','power' if i%2 else 'offline',f'Alarm {i}',stamp+i*3600,None if i==0 else stamp+i*3600+60))
    return stamp


def test_old_active_alarm_is_reachable_independently_of_latest_100(client):
    seed_alerts(); login(client)
    assert len(client.get('/shelly/api/alerts').json()) == 100  # Legacy contract unchanged.
    data = client.get('/shelly/api/alerts/history?status=active').json()
    assert data['total'] == 1 and data['rows'][0]['message'] == 'Alarm 0'
    assert data['active_total'] == 1


def test_alert_pages_stable_order_filters_and_clamp(client):
    stamp=seed_alerts(); login(client)
    first=client.get('/shelly/api/alerts/history?status=all&limit=25').json()
    second=client.get('/shelly/api/alerts/history?status=all&limit=25&offset=25').json()
    assert first['total']==125 and len(first['rows'])==25
    assert not {r['id'] for r in first['rows']} & {r['id'] for r in second['rows']}
    last=client.get('/shelly/api/alerts/history?status=all&limit=25&offset=1000').json()
    assert last['offset']==100 and len(last['rows'])==25
    data=client.get('/shelly/api/alerts/history?status=resolved&kind=power&start_day=2026-09-01&end_day=2026-09-01').json()
    assert data['total']==12
    assert all(stamp <= r['opened'] < stamp+86400 and r['kind']=='power' and r['resolved'] for r in data['rows'])
    empty=client.get('/shelly/api/alerts/history?kind=unknown&offset=100').json()
    assert empty['total']==0 and empty['offset']==0 and empty['rows']==[]


@pytest.mark.parametrize('query', ['limit=0','limit=101','offset=-1','offset=100001','status=invalid','start_day=not-a-date','start_day=2026-10-01&end_day=2026-09-01','start_day=2024-01-01&end_day=2026-01-01','end_day=9999-12-31'])
def test_alert_paging_validation(client,query):
    login(client)
    assert client.get('/shelly/api/alerts/history?'+query).status_code in (400,422)


def test_paged_reads_keep_auth_and_ack_guards(client):
    seed_alerts()
    assert client.get('/shelly/api/alerts/history').status_code==401
    headers=login(client,'viewer')
    assert client.get('/shelly/api/alerts/history').status_code==200
    assert client.post('/shelly/api/alerts/1/ack',headers=headers).status_code==403
    assert client.get('/shelly/api/production/audit?start=1&limit=10').status_code==403
    assert client.get('/shelly/api/production/shifts/entries/1/audit?limit=10').status_code==403


def test_legacy_audit_pagination_is_opt_in(client):
    with db.connect() as c:
        for i in range(1,41):
            c.execute('INSERT INTO production_audit(start,version,before_grams,after_grams,actor,source,reason,created) VALUES (?,?,?,?,?,?,?,?)',
                      (100,i,None,1000,'fixture','web','note',i))
    login(client)
    assert len(client.get('/shelly/api/production/audit?start=100').json())==40
    first=client.get('/shelly/api/production/audit?start=100&limit=10').json()
    second=client.get('/shelly/api/production/audit?start=100&limit=10&offset=10').json()
    assert first['total']==40 and [r['version'] for r in first['rows']]==list(range(40,30,-1))
    assert [r['version'] for r in second['rows']]==list(range(30,20,-1))
    assert client.get('/shelly/api/production/audit?start=100&limit=101').status_code==422


def test_entry_audit_pages_do_not_change_records(client):
    from test_production_accumulation import fixture, submit
    with db.connect() as c:
        day, start, schedule, config = fixture(c)
    headers = login(client)
    response = submit(client, headers, day, schedule['id'], '100', 'paged-audit-input')
    assert response.status_code == 200
    entry = response.json(); eid = entry['id']
    period = {'day': entry['operational_day'], 'schedule_id': entry['schedule_id'], 'shift_number': entry['shift_number']}
    for version in range(1, 13):
        response = client.put(f'/shelly/api/production/shifts/entries/{eid}', headers=headers,
                              json={**period, 'kg':str(100+version), 'expected_version':version, 'reason':'Audit fixture correction'})
        assert response.status_code == 200
    url = f'/shelly/api/production/shifts/entries/{eid}/audit'
    original = client.get(url).json()
    assert len(original) == 13
    first = client.get(url+'?limit=10').json()
    last = client.get(url+'?limit=10&offset=100').json()
    assert first['rows'] == original[:10]
    assert last['rows'] == original[10:] and last['offset'] == 10
    assert client.get(url).json() == original


def test_admin_ack_keeps_alarm_in_active_list_until_resolved(client):
    seed_alerts(); headers=login(client)
    assert client.post('/shelly/api/alerts/1/ack',headers=headers).status_code == 200
    data=client.get('/shelly/api/alerts/history').json()
    assert data['total'] == 1 and data['rows'][0]['acknowledged'] is not None
    assert data['rows'][0]['resolved'] is None


def test_list_first_layout_contracts():
    doc=document()
    form=doc.by_id('production-shift-form')
    assert doc.by_id('production-shift-list') not in list(form.walk())
    assert 'open' not in doc.by_id('production-shift-editor').attrs
    assert doc.by_id('production-shift-feedback') not in list(doc.by_id('production-shift-editor').walk())
    assert 'open' not in doc.by_id('production-history-filters').attrs
    assert doc.by_id('production-history-table').tag=='table'
    assert doc.by_id('production-detail-dialog').tag=='dialog'
    assert doc.by_id('production-detail-close').attrs['type']=='button'
    assert doc.by_id('alert-filter') and doc.by_id('alert-list')
    assert 'open' not in doc.by_id('settings-telegram-connection').attrs
    assert 'open' not in doc.by_id('production-receiver-panel').attrs
