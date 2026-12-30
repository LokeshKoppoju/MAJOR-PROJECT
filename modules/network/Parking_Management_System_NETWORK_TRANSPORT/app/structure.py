"""Floor/zone directory; removing a directory entry never deletes spaces."""
from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel,ConfigDict,Field
from .models import FacilityStructure,ParkingSlot

class StructureItem(BaseModel):
    model_config=ConfigDict(extra="forbid",allow_inf_nan=False)
    label:str=Field(min_length=1,max_length=100)
    elevation_m:float|None=Field(default=None,ge=-100,le=1000)

def directory(db):
    floors={};zones={}
    for s in db.query(ParkingSlot):
        floors[s.floor]={"code":s.floor,"label":s.floor,"elevation_m":None}
        zones[(s.floor,s.zone)]={"floor_code":s.floor,"code":s.zone,"label":s.zone}
    for row in db.query(FacilityStructure):
        if row.kind=="floor":floors[row.code]={"code":row.code,"label":row.label,"elevation_m":row.elevation_m}
        else:zones[(row.floor_code,row.code)]={"floor_code":row.floor_code,"code":row.code,"label":row.label}
    return {"floors":sorted(floors.values(),key=lambda x:x["code"]),"zones":sorted(zones.values(),key=lambda x:(x["floor_code"],x["code"]))}

def change(db,kind,code,floor,body,actor):
    from .services.parking_service import _lock_write_transaction,audit
    import re
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}",code):raise HTTPException(422,"Use a short floor or zone code containing letters, digits, underscore or hyphen")
    _lock_write_transaction(db)
    if kind=="zone" and floor not in {f['code'] for f in directory(db)['floors']}:raise HTTPException(422,"Create the floor first")
    key=(kind,floor if kind=="zone" else "",code)
    row=db.get(FacilityStructure,key)
    if body is None:
        occupied=db.query(ParkingSlot).filter(ParkingSlot.floor==(floor if kind=="zone" else code))
        if kind=="zone":occupied=occupied.filter(ParkingSlot.zone==code)
        if occupied.first():raise HTTPException(409,"Move or remove this area's spaces before deleting it; bookings must remain intact")
        if kind=="floor" and db.query(FacilityStructure).filter(FacilityStructure.kind=="zone",FacilityStructure.floor_code==code).first():raise HTTPException(409,"Remove the floor's empty zones first")
        if row is None:raise HTTPException(404,"Directory entry not found")
        db.delete(row)
    else:
        if row is None:row=FacilityStructure(kind=key[0],floor_code=key[1],code=key[2],label=body.label);db.add(row)
        row.label=body.label;row.elevation_m=body.elevation_m if kind=="floor" else None
    audit(db,"STAFF",actor,"FACILITY_STRUCTURE_UPDATED","facility_structure",code,{"kind":kind,"floor":floor,"deleted":body is None})
    db.commit();return directory(db)
