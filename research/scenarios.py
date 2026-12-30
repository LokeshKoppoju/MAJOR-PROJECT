"""The 15 required scenarios, plus one extra for the evidence-validation ablation."""

CAR, SUV = ("CAR", []), ("SUV", [])
EV = ("CAR", ["EV"])


def site(distance, price, bays, area="hitec"):
    return {"area": area, "distance": distance, "price": price, "bays": bays}


BASE = {"P1": site(300, 60, [CAR, CAR]), "P2": site(900, 40, [CAR, EV]),
        "P3": site(1500, 50, [CAR, SUV]), "P4": site(2500, 80, [CAR])}
AREAS = {**BASE, "G1": site(16000, 30, [CAR], "gachibowli"), "G2": site(17000, 45, [CAR], "gachibowli")}
REQUEST = {"destination": "hitec", "hours": 2}
DEAD = ["unavailable"] * 20

# id: (name, facilities, request, action, options)
SCENARIOS = {
    "S01": ("simple discovery", BASE, REQUEST, "discover", {}),
    "S02": ("EV charging required", BASE, {**REQUEST, "features": ("EV",)}, "discover", {}),
    "S03": ("vehicle compatibility", BASE, {**REQUEST, "vehicle_type": "SUV"}, "discover", {}),
    "S04": ("price preference", BASE, {**REQUEST, "preference": "cheapest", "budget_minor": 5500}, "discover", {}),
    "S05": ("facility already known", BASE, {**REQUEST, "facility_id": "P3"}, "discover", {}),
    "S06": ("no available bays", BASE, {**REQUEST, "vehicle_type": "TRUCK"}, "discover", {}),
    "S07": ("suspension during discovery", BASE, REQUEST, "discover", {"hooks": {"suspend_after_search": "P1"}}),
    "S08": ("availability changes before commit", BASE, REQUEST, "book",
            {"hooks": {"take_slot_before_commit": "P1"}}),
    "S09": ("discovery timeout", BASE, REQUEST, "discover", {"faults": {("search", None): ["timeout"]}}),
    "S10": ("one PMS unavailable", BASE, REQUEST, "discover", {"faults": {("availability", "P2"): DEAD}}),
    "S11": ("destination changes", AREAS, REQUEST, "change", {"change": {"destination": "gachibowli"}}),
    "S12": ("duration changes", BASE, REQUEST, "change", {"change": {"hours": 4}}),
    "S13": ("duplicate booking request", BASE, REQUEST, "duplicate", {}),
    "S14": ("payment response timeout", BASE, REQUEST, "pay", {"faults": {("pay", "P1"): ["lost_response"]}}),
    "S15": ("simultaneous customers", {"P1": site(300, 60, [CAR, CAR]), "P2": site(900, 40, [CAR])},
            REQUEST, "concurrent", {"customers": 6}),
    "X01": ("corrupted availability evidence (extra)", BASE, REQUEST, "discover",
            {"faults": {("availability", "P2"): ["corrupt"]}}),
}
# Scenarios with an injected fault that a correct system can recover from.
RECOVERABLE = {"S07", "S08", "S09", "S10", "S14", "X01"}
