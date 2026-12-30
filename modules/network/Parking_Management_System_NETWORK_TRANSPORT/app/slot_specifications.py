"""Measured bay compatibility and independent EV charger status.
No dimensions or installed charger are inferred from a slot code or label.
"""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .models import SlotSpecification

VehicleKind = Literal["CAR", "SUV", "MOTORCYCLE", "VAN", "TRUCK"]
class Dimensions(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    length_m: float = Field(gt=0, le=30)
    width_m: float = Field(gt=0, le=10)
    height_m: float = Field(gt=0, le=10)

class Charger(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    charger_type: Literal["AC", "DC"]
    connector: str = Field(min_length=1, max_length=60)
    power_kw: float = Field(gt=0, le=1000)
    price_per_kwh: float = Field(ge=0, le=10000)
    status: Literal["AVAILABLE", "IN_USE", "OFFLINE", "UNKNOWN"] = "UNKNOWN"

class Specification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dimensions: Dimensions
    # Each envelope includes the operator's required clearance, in metres.
    vehicle_envelopes: dict[VehicleKind, Dimensions] = Field(min_length=1, max_length=5)
    charger: Charger | None = None

    @model_validator(mode="after")
    def require_at_least_one_fit(self):
        if not any(all(getattr(self.dimensions,k)>=getattr(v,k) for k in ("length_m","width_m","height_m")) for v in self.vehicle_envelopes.values()):
            raise ValueError("At least one configured vehicle envelope must fit this space")
        return self

def details(slot):
    if slot.specification is None:
        return {"dimensions":None,"vehicle_envelopes":{},"charger":None,"dimensions_recorded":False}
    return {**slot.specification.data,"dimensions_recorded":True}

def compatible(slot, vehicle_type, required_features=()):
    if not set(required_features).issubset(slot.features or []):return False
    spec=slot.specification.data if slot.specification is not None else None
    if spec is None:return slot.vehicle_type==vehicle_type
    envelope=spec["vehicle_envelopes"].get(vehicle_type)
    if not envelope:return False
    if any(spec["dimensions"][key]<envelope[key] for key in ("length_m","width_m","height_m")):return False
    # A parking space and its charger have independent availability.
    if "EV" in required_features and (spec.get("charger") or {}).get("status")!="AVAILABLE":return False
    return True

def save_specification(db, slot_code, body, actor):
    from .services.parking_service import audit
    from .models import ParkingSlot
    # Reuse the existing serialized write and live/future-booking guard.
    slot=db.query(ParkingSlot).filter(ParkingSlot.slot_code==slot_code.upper()).first()
    if slot is None:
        from fastapi import HTTPException
        raise HTTPException(404,"Slot not found")
    from .services.parking_service import _lock_for_slot_transaction, ParkingError, utc_now, _reservation_protected_end, BLOCKING_RESERVATION_STATUSES, ACTIVE_SESSION_STATUSES
    from .models import Reservation, ParkingSession
    _lock_for_slot_transaction(db,slot)
    db.refresh(slot)
    now=utc_now()
    for reservation in db.query(Reservation).filter(Reservation.slot_id==slot.id,Reservation.status.in_(BLOCKING_RESERVATION_STATUSES)):
        if reservation.status=="HELD" and (reservation.hold_expires_at is None or reservation.hold_expires_at<=now):continue
        if reservation.status=="REASSIGNMENT_PENDING" or _reservation_protected_end(reservation)>now:
            raise ParkingError(409,"Cannot change space specifications while a live or future reservation depends on them")
    if db.query(ParkingSession).join(Reservation).filter(Reservation.slot_id==slot.id,ParkingSession.status.in_(ACTIVE_SESSION_STATUSES)).first():
        raise ParkingError(409,"Cannot change specifications during an active parking session")
    data=body.model_dump(mode="json")
    if data.get("charger") and "EV" not in (slot.features or []):
        raise ParkingError(422,"Add the EV feature to the slot before configuring its charger")
    if slot.specification is None:slot.specification=SlotSpecification(data=data)
    else:slot.specification.data=data
    audit(db,"STAFF",actor,"SLOT_SPECIFICATIONS_UPDATED","slot",slot.id,{"specification":data})
    db.commit()
    return details(slot)
