"""Bounded, direct customer gate workflow; never called from model planning.

The gateway verifies the actor and scoped credential, then the real PMS still
authorizes the operation and drives signed PAC. Session and notification roles
only observe authoritative results. No role retries the gate or writes duplicate
notifications.
"""

from dataclasses import dataclass, field
import logging
import sqlite3
from time import monotonic
from uuid import uuid4

from fastapi import HTTPException

from .agent_runtime import finish, record, start

_LOG = logging.getLogger(__name__)
_EXPECTED = {
    'entry': ('access', 'ACTIVE', 'CONFIRMED', 'ENTRY_CONFIRMED'),
    'exit': ('exit', 'CLOSED', 'COMPLETED', 'SESSION_COMPLETED'),
}


@dataclass(frozen=True)
class CredentialEvidence:
    parking_id: str
    reservation_id: str = field(repr=False)
    slot_code: str | None = field(repr=False)


@dataclass(frozen=True)
class GateOutcome:
    parking_id: str
    reservation_id: str = field(repr=False)
    slot_code: str | None = field(repr=False)
    pac_acknowledged: bool
    result: dict = field(repr=False)


def _normal_plate(value):
    return ''.join(ch for ch in value.upper() if ch.isalnum()) if isinstance(value, str) else ''


class CredentialSpecialist:
    def verify(self, dbconn, actor, direction, scan, digest, gate_routes, pms_call):
        # Match the local credential to the authenticated subject; never trace
        # the token, its digest, or its plate. PMS re-verifies at execution.
        with dbconn() as db:
            row=db.execute('SELECT reservation_id,parking_id FROM credentials WHERE qr_hash=? AND user_id=?',
                           (digest(scan.qr_token),actor['id'])).fetchone()
        if row is None:
            raise HTTPException(403,'Unknown, expired, or unowned local credential')
        pid,rid=row['parking_id'],row['reservation_id']
        if gate_routes.get(scan.gate_id)!=(pid,direction.upper()):
            raise HTTPException(403,'Wrong gate or facility direction')
        booking=pms_call(actor,'GET','/reservations/'+rid,parking_id=pid)
        if not isinstance(booking,dict) or booking.get('reservation_id')!=rid:
            raise HTTPException(502,'Facility PMS returned unexpected reservation evidence')
        plate=booking.get('vehicle_plate')
        owned=pms_call(actor,'GET','/vehicles')
        if not isinstance(owned,dict) or not isinstance(owned.get('vehicles',[]),list):
            raise HTTPException(502,'Facility PMS did not return vehicle ownership evidence')
        if not plate or not any(isinstance(v,dict) and v.get('plate_number')==plate for v in owned.get('vehicles',[])):
            raise HTTPException(403,'Vehicle no longer belongs to account')
        if _normal_plate(plate)!=_normal_plate(scan.observed_plate):
            raise HTTPException(403,'Wrong vehicle plate')
        slot=booking.get('slot_code')
        return CredentialEvidence(pid,rid,slot if isinstance(slot,str) else None)


class GateSpecialist:
    def execute(self, actor, direction, scan, credential, pms_call):
        # Single trusted call. No retries even if acknowledgement is lost.
        result=pms_call(actor,'POST','/access/'+direction,scan.model_dump(),
                        parking_id=credential.parking_id,device=True)
        if not isinstance(result,dict):
            raise HTTPException(502,'Facility PMS did not return an access outcome')
        evidence=result.get('gate_command')
        acknowledged=(result.get('barrier_opened') is True and isinstance(evidence,dict)
                      and evidence.get('gate_status')=='OPENED'
                      and not result.get('idempotent') and not evidence.get('idempotent_replay'))
        return acknowledged,result


class SessionSpecialist:
    def inspect(self, actor, direction, credential, result, pms_call):
        _,expected_session,expected_reservation,_=_EXPECTED[direction]
        booking=pms_call(actor,'GET','/reservations/'+credential.reservation_id,
                         parking_id=credential.parking_id)
        if not isinstance(booking,dict) or booking.get('reservation_id')!=credential.reservation_id:
            return None
        session=booking.get('session')
        session_id=result.get('session_id')
        if (not isinstance(session,dict) or not isinstance(session_id,str)
                or session.get('session_id')!=session_id
                or session.get('status')!=expected_session
                or booking.get('status')!=expected_reservation):
            return None
        return expected_session


class NotificationSpecialist:
    def find(self, actor, direction, credential, pms_call):
        _,_,_,expected_event=_EXPECTED[direction]
        data=pms_call(actor,'GET','/notifications',parking_id=credential.parking_id)
        rows=data.get('notifications') if isinstance(data,dict) else None
        if not isinstance(rows,list):
            return None
        if any(isinstance(row,dict) and row.get('reservation_id')==credential.reservation_id
               and row.get('event_type')==expected_event for row in rows[:200]):
            return expected_event
        return None


class _Trace:
    """Write only workflow metadata. Trace availability never changes gate control."""
    def __init__(self, dbconn, actor, direction):
        self.dbconn=dbconn
        self.intent='gate_'+direction
        try:
            self.run_id=start(dbconn,actor,self.intent)
        except sqlite3.Error:
            _LOG.warning('Unable to start ParkFlow gate workflow trace')
            self.run_id=None

    def emit(self, agent, event, job, status='OK', parent=None, **metadata):
        if self.run_id:
            try:
                record(self.dbconn,self.run_id,agent,event,{'job_id':job,**metadata},status,parent)
            except sqlite3.Error:
                _LOG.warning('Unable to append ParkFlow gate workflow trace')

    def end(self, status):
        if self.run_id:
            try:
                finish(self.dbconn,self.run_id,status,self.intent)
            except sqlite3.Error:
                _LOG.warning('Unable to complete ParkFlow gate workflow trace')


def _elapsed(started):
    return int((monotonic()-started)*1000)


def run_customer_gate(dbconn, actor, direction, scan, *, digest, gate_routes, pms_call):
    """Run scoped credential/access and read-only post-ACK jobs exactly once."""
    if direction not in _EXPECTED:
        raise HTTPException(422,'Invalid gate direction')
    gate_agent=_EXPECTED[direction][0]
    trace=_Trace(dbconn,actor,direction)
    credential_job=str(uuid4())
    trace.emit('credential','CREDENTIAL_VERIFICATION_REQUESTED',credential_job)
    t=monotonic()
    try:
        credential=CredentialSpecialist().verify(dbconn,actor,direction,scan,digest,gate_routes,pms_call)
    except Exception as exc:
        status='REJECTED' if isinstance(exc,HTTPException) and exc.status_code<500 else 'FAILED'
        trace.emit('credential','CREDENTIAL_NOT_VERIFIED',credential_job,status,elapsed_ms=_elapsed(t))
        trace.end(status)
        raise
    trace.emit('credential','SCOPED_CREDENTIAL_VERIFIED',credential_job,elapsed_ms=_elapsed(t))

    gate_job=str(uuid4())
    trace.emit(gate_agent,'TRUSTED_GATE_REQUESTED',gate_job,parent='credential',upstream_job_id=credential_job)
    t=monotonic()
    try:
        acknowledged,result=GateSpecialist().execute(actor,direction,scan,credential,pms_call)
    except Exception as exc:
        status=('REJECTED' if isinstance(exc,HTTPException) and exc.status_code<500
                and exc.status_code not in {408,429} else 'UNCERTAIN')
        trace.emit(gate_agent,'TRUSTED_GATE_NOT_CONFIRMED',gate_job,status,'credential',
                   upstream_job_id=credential_job,elapsed_ms=_elapsed(t))
        trace.end(status)
        raise
    trace.emit(gate_agent,'AUTHORITATIVE_GATE_RESULT',gate_job,'OK' if acknowledged else 'NO_NEW_ACCESS','credential',
               upstream_job_id=credential_job,elapsed_ms=_elapsed(t),pac_acknowledged=acknowledged)
    flow=GateOutcome(credential.parking_id,credential.reservation_id,credential.slot_code,acknowledged,result)
    if not acknowledged:
        trace.end('NO_NEW_ACCESS')
        return flow

    # The attempt already happened: optional reads may report an unverified
    # outcome, but they must never replay, reverse, or obscure the gate result.
    session_job=str(uuid4())
    trace.emit('session','SESSION_EVIDENCE_REQUESTED',session_job,parent=gate_agent,upstream_job_id=gate_job)
    t=monotonic()
    try:
        state=SessionSpecialist().inspect(actor,direction,credential,result,pms_call)
    except Exception:
        state=None
    trace.emit('session','SESSION_EVIDENCE_RESULT',session_job,'OK' if state else 'UNVERIFIED',gate_agent,
               upstream_job_id=gate_job,elapsed_ms=_elapsed(t),state=state)
    if not state:
        trace.end('ACKNOWLEDGED_SESSION_UNVERIFIED')
        return flow

    notification_job=str(uuid4())
    trace.emit('notification','NOTIFICATION_EVIDENCE_REQUESTED',notification_job,parent='session',upstream_job_id=session_job)
    t=monotonic()
    try:
        event=NotificationSpecialist().find(actor,direction,credential,pms_call)
    except Exception:
        event=None
    trace.emit('notification','NOTIFICATION_EVIDENCE_RESULT',notification_job,'OK' if event else 'UNVERIFIED','session',
               upstream_job_id=session_job,elapsed_ms=_elapsed(t),notification_type=event)
    trace.end('COMPLETED' if event else 'SESSION_VERIFIED_NOTIFICATION_UNVERIFIED')
    return flow
