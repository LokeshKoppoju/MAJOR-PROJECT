"""Tenant-scoped display positions. A position never creates or modifies a PMS slot."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from .portals_api import agency_user, core

router = APIRouter()


class Placement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    slot_code: str = Field(min_length=1, max_length=32)
    column: int = Field(ge=1, le=40)
    row: int = Field(ge=1, le=60)


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS floor_positions(
        facility TEXT,code TEXT,floor TEXT,zone TEXT,x INTEGER,y INTEGER,
        PRIMARY KEY(facility,code),UNIQUE(facility,floor,zone,x,y))""")


def position_slots(pid, slots):
    with core().dbconn() as db:
        schema(db)
        coords = {
            (s["code"], s["floor"], s["zone"]): (s["x"], s["y"])
            for s in db.execute(
                "SELECT * FROM floor_positions WHERE facility=?", (pid,)
            )
        }
    for s in slots:
        key = s["slot_code"], s["floor"], s["zone"]
        if key in coords:
            s["position"] = dict(zip(("column", "row"), coords[key]))
    return slots


@router.put("/api/agency/facilities/{pid}/position")
def place(pid: str, body: Placement, req: Request):
    import sqlite3

    user, _ = agency_user(req, pid, manager=True)
    inventory = core().pms_call(user, "GET", "/slots", parking_id=pid)["slots"]
    slot = next((s for s in inventory if s["slot_code"] == body.slot_code), None)
    if not slot:
        raise HTTPException(404, "Unknown PMS slot")
    with core().dbconn() as db:
        schema(db)
        db.execute("BEGIN IMMEDIATE")
        # Clean obsolete coordinates only after the full inventory read succeeded.
        live = {(s["slot_code"], s["floor"], s["zone"]) for s in inventory}
        for row in db.execute(
            "SELECT code,floor,zone FROM floor_positions WHERE facility=?", (pid,)
        ).fetchall():
            if tuple(row) not in live:
                db.execute(
                    "DELETE FROM floor_positions WHERE facility=? AND code=?",
                    (pid, row["code"]),
                )
        try:
            db.execute(
                """INSERT INTO floor_positions VALUES(?,?,?,?,?,?)
            ON CONFLICT(facility,code) DO UPDATE SET floor=excluded.floor,zone=excluded.zone,x=excluded.x,y=excluded.y""",
                (
                    pid,
                    body.slot_code,
                    slot["floor"],
                    slot["zone"],
                    body.column,
                    body.row,
                ),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(
                409, "That position is occupied in this floor and zone"
            ) from None
    core().audit(
        user["id"], "position_slot", "OK", dict(facility=pid, **body.model_dump())
    )
    return body
