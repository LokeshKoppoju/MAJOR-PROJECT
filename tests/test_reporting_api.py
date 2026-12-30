from datetime import date
from contextlib import closing
import csv
from io import StringIO
from fastapi import HTTPException
from application import main, reporting_api
from test_support_api import clients


DAYS = {
    **dict.fromkeys(reporting_api.COUNTS, 0),
    'date': '2026-12-10', 'reservations_created': 3,
    'payments_succeeded': 2, 'sandbox_gross_minor': 10001,
}


def upstream(parking_id, *, start='2026-12-10', end='2026-12-10'):
    return {'facility_id':parking_id,'start':start,'end':end,'currency':'INR','payments_mode':'SANDBOX',
            'snapshot':{k:{'ACTIVE':1} for k in reporting_api.SNAPSHOTS},
            'days':[DAYS.copy()], 'extra_private':'not authorized for export'}


def test_agency_manager_scope_export_and_admin_totals(clients, monkeypatch):
    with closing(main.dbconn()) as db:
        db.execute("INSERT INTO agencies(agency_id,name,status) VALUES('a1','Agency','ACTIVE')")
        db.execute("INSERT INTO agency_staff(agency_id,user_id,role) VALUES('a1','agency','manager')")
        db.execute("INSERT INTO agency_facilities(agency_id,parking_id) VALUES('a1','PARK-001')")
        db.commit()
    calls = []
    def pms(user, method, path, *, params, parking_id):
        assert (method, path) == ('GET','/staff/reports/operations')
        calls.append(parking_id)
        return upstream(parking_id, **params)
    monkeypatch.setattr(main,'pms_call',pms)
    query = '?start=2026-12-10&end=2026-12-10&group=month'
    admin = '/api/admin/reports/operations' + query
    agency = '/api/agency/facilities/{}/reports/operations'+query
    assert clients['anon'].get(admin).status_code == 401
    assert clients['alice'].get(admin).status_code == 403
    assert clients['agency'].get(admin).status_code == 403
    assert clients['agency'].get(agency.format('PARK-002')).status_code == 403
    assert not calls
    result = clients['agency'].get(agency.format('PARK-001')+'&format=csv')
    assert result.status_code == 200, result.text
    rows = list(csv.DictReader(StringIO(result.text)))
    assert calls == ['PARK-001']
    assert [x['period_utc'] for x in rows] == ['2026-12','TOTAL']
    assert rows[0]['sandbox_gross_minor'] == '10001' and rows[0]['payments_mode'] == 'SANDBOX'
    result = clients['admin'].get(admin)
    assert result.status_code == 200, result.text
    assert result.json()['totals']['sandbox_gross_minor'] == 20002
    assert 'extra_private' not in result.text
    with closing(main.dbconn()) as db:
        db.execute("UPDATE agencies SET status='SUSPENDED' WHERE agency_id='a1'")
        db.commit()
    assert clients['agency'].get(agency.format('PARK-001')).status_code == 403


def test_reports_fail_closed_on_offline_and_mismatched_facility(clients, monkeypatch):
    def offline(*args, **kwargs):
        raise HTTPException(503, 'private location')
    url = '/api/admin/reports/operations?start=2026-12-10&end=2026-12-10'
    monkeypatch.setattr(main,'pms_call',offline)
    result = clients['admin'].get(url)
    assert result.status_code == 503 and 'private location' not in result.text
    monkeypatch.setattr(main,'pms_call',lambda *a, **k:upstream('NOT-THIS-FACILITY'))
    assert clients['admin'].get(url).status_code == 502
    assert clients['admin'].get(url.replace('start=2026-12-10','start=2024-01-01')).status_code == 422


def test_csv_escapes_formula_like_value():
    payload = {'start':'2026-12-10','end':'2026-12-10','group':'day',
               'facilities':[{'parking_id':' =value','rows':[],'totals':dict.fromkeys(reporting_api.COUNTS,0)}]}
    rows = list(csv.DictReader(StringIO(reporting_api.csv_report(payload).body.decode())))
    assert rows[0]['facility'] == "' =value"
