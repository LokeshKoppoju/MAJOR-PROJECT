"""Seed two distinct LOCAL HTTP-backed facilities, never production sample/unreachable hosts."""
import os, sys
from pathlib import Path
from datetime import time
from sqlalchemy import select
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.hyderabad_demo import credential
from scripts.facility_registry import configured_facilities
sys.path.insert(0,str(ROOT/'modules/network/Parking_Network_Module_HTTP_TRANSPORT/Parking_Network_Module'))
from app.database import create_database
from app.config import settings
from app.models import (Operator,VehicleType,Feature,Facility,FacilityVehicleType,FacilityFeature,FacilityCredential,OperatingHour)
from app.security import encrypt_secret

LOCATIONS=[('PARK-001','Central Metro Parking','Central Metro Road, Hyderabad',17.4408,78.3489,8001,'NETWORK_CREDENTIAL_SECRET'),
           ('PARK-002','Lakeview Public Parking','Lakeview Avenue, Hyderabad',17.4510,78.3590,8002,'NETWORK_CREDENTIAL_SECRET_2')]

def main():
    dbx=create_database(settings.database_url)
    with dbx.session_factory() as db:
        op=db.scalar(select(Operator).where(Operator.name=='ParkFlow Local Demo'))
        if op is None:
            op=Operator(name='ParkFlow Local Demo',status='ACTIVE');db.add(op);db.flush()
        for code in ['CAR','SUV','MOTORCYCLE','VAN','TRUCK']:
            if not db.scalar(select(VehicleType).where(VehicleType.code==code)):
                db.add(VehicleType(code=code,name=code,is_active=True))
        for code in ['COVERED','ACCESSIBLE','EV_CHARGING']:
            if not db.scalar(select(Feature).where(Feature.code==code)):
                db.add(Feature(code=code,name=code,is_active=True))
        db.flush()
        expanded = os.getenv('PARKFLOW_HYDERABAD_DEMO') == 'true'
        profiles = {f.parking_id: f for f in configured_facilities(os.environ['APP_DATABASE'])} if expanded else {}
        locations = [(f.parking_id, f.name, f.address, f.latitude, f.longitude, f.port, None)
                     for f in profiles.values()] if expanded else LOCATIONS
        for parking_id,name,address,lat,lon,port,secret_name in locations:
            profile = profiles.get(parking_id)
            secret = credential(profile, os.environ) if profile else os.environ.get(secret_name, '')
            if len(secret) < 32:
                raise RuntimeError(f'Missing strong facility credential for {parking_id}')
            fac=db.get(Facility,parking_id)
            # An agency-created garage has no bays yet: it starts private and
            # claims nothing. The gateway fills these in from its PMS and the
            # administrator's decision (application/publication.py).
            agency_created = bool(profile and not profile.floors)
            if fac is None:
                fac=Facility(parking_id=parking_id,operator_id=op.operator_id,name=name,normalized_name=name.lower(),
                             description=('Agency-managed parking facility' if profile and not profile.floors else 'Seeded Hyderabad demo garage' if profile else 'Local independent PMS'),address=address,
                             latitude=lat,longitude=lon,timezone='Asia/Kolkata',api_base_url=f'http://127.0.0.1:{port}',
                             pms_facility_ref=parking_id,api_version='v1',registration_status='PENDING' if agency_created else 'ACTIVE',
                             health_status='UNKNOWN')
                db.add(fac);db.flush()
                for vt in db.scalars(select(VehicleType)).all():
                    if not agency_created and (not profile or vt.code in {"CAR", "SUV", "MOTORCYCLE"}):
                        db.add(FacilityVehicleType(parking_id=parking_id,vehicle_type_id=vt.vehicle_type_id))
                for code in ([] if agency_created else ['COVERED','ACCESSIBLE','EV_CHARGING']):
                    if profile and code == 'EV_CHARGING' and not profile.ev_count:
                        continue
                    feat=db.scalar(select(Feature).where(Feature.code==code))
                    db.add(FacilityFeature(parking_id=parking_id,feature_id=feat.feature_id,support_status='SUPPORTED',operational_status='UNKNOWN'))
                for day in ([] if agency_created else range(7)):
                    db.add(OperatingHour(parking_id=parking_id,day_of_week=day,opens_at=time.fromisoformat(profile.opens) if profile else time(0,0),
                                         closes_at=time.fromisoformat(profile.closes.replace('24:00','00:00')) if profile else time(0,0),is_closed=False))
            cred=db.scalar(select(FacilityCredential).where(FacilityCredential.parking_id==parking_id,FacilityCredential.status=='ACTIVE'))
            if cred is None:
                db.add(FacilityCredential(parking_id=parking_id,credential_reference='parkflow-'+parking_id,
                        secret_encrypted=encrypt_secret(secret),status='ACTIVE'))
            else:
                # The local seed must rotate stale credentials when .env changes.
                # Never log or display the plaintext secret.
                cred.secret_encrypted=encrypt_secret(secret)
        db.commit()
        print(f'ParkFlow Network registered {len(locations)} local HTTP PMS facilities')
if __name__=='__main__':main()
