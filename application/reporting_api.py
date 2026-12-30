"""Authorized aggregation and spreadsheet-safe CSV export of facility reports."""
from datetime import date, datetime, timedelta, timezone
import csv
from io import StringIO
from typing import Literal
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from .portals_api import agency_user, core

router = APIRouter()
COUNTS = ('reservations_created', 'reservations_now_cancelled', 'entries', 'exits',
          'payments_succeeded', 'payments_failed', 'payments_pending', 'sandbox_gross_minor')
SNAPSHOTS = ('slot_operational_statuses', 'reservation_statuses', 'session_statuses')


def period(start, end):
    end = end or datetime.now(timezone.utc).date()
    start = start or end - timedelta(days=min(29, end.toordinal() - 1))
    if not 0 <= (end - start).days <= 365 or end == date.max:
        raise HTTPException(422, 'Select an inclusive period of up to 366 days')
    return start, end


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError('Invalid report count')
    return value


def _facility(user, pid, start, end, group):
    try:
        data = core().pms_call(user, 'GET', '/staff/reports/operations',
                               params={'start': start.isoformat(), 'end': end.isoformat()}, parking_id=pid)
    except HTTPException as exc:
        raise HTTPException(503, 'Report unavailable: a facility service did not respond') from exc
    try:
        if (data['facility_id'], data['start'], data['end'], data['currency'], data['payments_mode']) != (
                pid, start.isoformat(), end.isoformat(), 'INR', 'SANDBOX'):
            raise ValueError('Report identity or currency mismatch')
        snapshot = {key: {str(status): _count(n) for status,n in data['snapshot'][key].items()} for key in SNAPSHOTS}
        days = set()
        grouped = {}
        totals = dict.fromkeys(COUNTS, 0)
        for item in data['days']:
            day = date.fromisoformat(item['date'])
            if not start <= day <= end or day in days:
                raise ValueError('Invalid report date')
            days.add(day)
            key = day.isoformat() if group == 'day' else day.isoformat()[:7]
            bucket = grouped.setdefault(key, dict.fromkeys(COUNTS, 0))
            for metric in COUNTS:
                amount = _count(item[metric])
                bucket[metric] += amount
                totals[metric] += amount
        return {'parking_id': pid, 'snapshot': snapshot, 'totals': totals,
                'rows': [{'period_utc': key, **values} for key, values in sorted(grouped.items())]}
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(502, 'Facility report was not verified') from exc


def report(user, ids, start, end, group):
    start, end = period(start, end)
    facilities = [_facility(user, pid, start, end, group) for pid in sorted(ids)]
    totals = {key: sum(x['totals'][key] for x in facilities) for key in COUNTS}
    return {'start': start.isoformat(), 'end': end.isoformat(), 'group': group, 'timezone': 'UTC',
            'currency': 'INR', 'payments_mode': 'SANDBOX', 'totals': totals, 'facilities': facilities}


def _spreadsheet_cell(value):
    if isinstance(value, str) and (value.lstrip(' \t\r\n\v\f\ufeff').startswith(('=', '+', '-', '@'))
                                  or value.startswith(('\t', '\r', '\n'))):
        return "'" + value
    return value


def csv_report(payload):
    buffer = StringIO(newline='')
    writer = csv.writer(buffer)
    writer.writerow(('facility', 'start_utc', 'end_utc', 'period_utc', 'period_type', 'currency', 'payments_mode', *COUNTS))
    for facility in payload['facilities']:
        for line in [*facility['rows'], {'period_utc': 'TOTAL', **facility['totals']}]:
            writer.writerow([_spreadsheet_cell(value) for value in
                (facility['parking_id'], payload['start'], payload['end'], line['period_utc'],
                 payload['group'], 'INR', 'SANDBOX', *(line[key] for key in COUNTS))])
    return Response(buffer.getvalue(), media_type='text/csv',
                    headers={'Content-Disposition': 'attachment; filename="parkflow-operations.csv"',
                             'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


@router.get('/api/admin/reports/operations')
def admin_report(req: Request, start: date | None = None, end: date | None = None,
                 group: Literal['day', 'month'] = 'day', format: Literal['json', 'csv'] = 'json'):
    m = core()
    user = m.identity(req, 'operator')
    payload = report(user, m.PMS_ROUTES, start, end, group)
    if format == 'csv':
        m.audit(user['id'], 'platform_operations_export', 'SUCCESS')
        return csv_report(payload)
    return payload


@router.get('/api/agency/facilities/{pid}/reports/operations')
def agency_report(pid: str, req: Request, start: date | None = None, end: date | None = None,
                  group: Literal['day', 'month'] = 'day', format: Literal['json', 'csv'] = 'json'):
    user, _ = agency_user(req, pid, manager=True)
    payload = report(user, [pid], start, end, group)
    if format == 'csv':
        core().audit(user['id'], 'agency_operations_export', 'SUCCESS', {'parking_id': pid})
        return csv_report(payload)
    return payload
