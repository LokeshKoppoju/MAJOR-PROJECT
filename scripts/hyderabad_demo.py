"""Local demonstration directory. Addresses identify areas, not real garage operators."""
from dataclasses import asdict, dataclass
import json


@dataclass(frozen=True)
class FacilitySeed:
    parking_id: str
    port: int
    name: str
    area: str
    road: str
    latitude: float
    longitude: float
    opens: str
    closes: str
    floors: tuple[tuple[str, int], ...]
    hourly_price: int
    ev_count: int
    custom_address: str | None = None

    @property
    def address(self):
        return self.custom_address or f"{self.road}, {self.area}, Hyderabad, Telangana"

    def payload(self):
        return json.dumps(asdict(self) | {"address": self.address})


# Pins are representative points in Hyderabad neighbourhoods.
AREAS = (
    ("Central Metro Parking", "Hitech City", "HITEC City Main Road", 17.4435, 78.3772, "00:00", "24:00", (("G", 10), ("B1", 15), ("B2", 15)), 45, 5),
    ("Lakeview Public Parking", "Madhapur", "Durgam Cheruvu Road", 17.4319, 78.3899, "00:00", "24:00", (("G", 16), ("B1", 20)), 40, 3),
    ("Gachibowli Business Parking", "Gachibowli", "Gachibowli Main Road", 17.4401, 78.3498, "06:00", "23:00", (("G", 12), ("B1", 18), ("B2", 14)), 50, 6),
    ("Kondapur Market Parking", "Kondapur", "Kondapur Main Road", 17.4672, 78.3605, "06:00", "22:00", (("G", 18), ("B1", 16)), 35, 2),
    ("Kukatpally Metro Parking", "Kukatpally", "Mumbai Highway", 17.4843, 78.4113, "05:30", "23:30", (("G", 20), ("L1", 18)), 30, 2),
    ("Ameerpet Junction Parking", "Ameerpet", "Ameerpet Main Road", 17.4358, 78.4455, "06:00", "23:00", (("G", 14), ("B1", 18)), 35, 0),
    ("Begumpet Station Parking", "Begumpet", "Begumpet Main Road", 17.4379, 78.4564, "00:00", "24:00", (("G", 19), ("L1", 16)), 40, 2),
    ("Secunderabad Station Parking", "Secunderabad", "Station Road", 17.4344, 78.5012, "00:00", "24:00", (("G", 22), ("L1", 23)), 45, 4),
    ("Banjara Hills Avenue Parking", "Banjara Hills", "Road No. 12", 17.4106, 78.4397, "07:00", "23:00", (("G", 13), ("B1", 21)), 55, 4),
    ("Jubilee Hills District Parking", "Jubilee Hills", "Road No. 36", 17.4318, 78.4084, "07:00", "23:30", (("G", 14), ("B1", 24)), 60, 5),
    ("Uppal Metro Parking", "Uppal", "Inner Ring Road", 17.4004, 78.5606, "05:30", "23:30", (("G", 20), ("L1", 16)), 25, 0),
    ("Financial District Garage", "Financial District", "Nanakramguda Main Road", 17.4147, 78.3410, "00:00", "24:00", (("G", 12), ("B1", 18), ("B2", 18)), 55, 7),
)

FACILITIES = tuple(
    FacilitySeed(f"PARK-{i:03d}", {1: 8001, 2: 8002}.get(i, 8100+i), *area)
    for i, area in enumerate(AREAS, 1)
)


def gate_prefix(parking_id):
    return {"PARK-001": "demo", "PARK-002": "demo2"}.get(parking_id, parking_id.lower())


def credential(facility, configuration):
    if facility.parking_id in {"PARK-001", "PARK-002"}:
        key = "NETWORK_CREDENTIAL_SECRET" if facility.port == 8001 else "NETWORK_CREDENTIAL_SECRET_2"
        return configuration[key]
    from hashlib import sha256
    from hmac import new

    return new(configuration["NETWORK_CREDENTIAL_SECRET"].encode(),
               ("parkflow/local-pms/" + facility.parking_id).encode(), sha256).hexdigest()

def location_aliases():
    aliases = {name.casefold(): f.parking_id for f in FACILITIES for name in (f.name, f.area)}
    aliases.update({"central metro": "PARK-001", "central metro road": "PARK-001",
                    "hitec city": "PARK-001", "hitec city main road": "PARK-001"})
    return aliases
