from research.run import requirement_satisfaction
from application.orchestration.contracts import TaskRequest


class MetricsWorld:
    spec = {
        "P1": {"area": "hitec", "distance": 300, "price": 60},
        "P2": {"area": "gachibowli", "distance": 17000, "price": 45},
    }
    suspended = set()

    def truth(self, request):
        return [pid for pid, row in self.spec.items()
                if (not request.destination or row["area"] == request.destination)
                and (request.facility_id is None or pid == request.facility_id)
                and (request.budget_minor is None or row["price"] * 100 <= request.budget_minor)
                and (request.max_distance_meters is None or row["distance"] <= request.max_distance_meters)
                and self._free(pid, request)]

    def _free(self, pid, request):
        return ["A01"]


def test_requirement_satisfaction_separates_constraint_score_from_success():
    world = MetricsWorld()
    request = TaskRequest(destination="hitec", budget_minor=6500, max_distance_meters=1000)
    score, detail = requirement_satisfaction(world, request,
        {"status": "OK", "ranking": ["P1"]})
    assert score == 1.0
    assert detail["constraint_precision"] == 1.0
    assert detail["constraint_recall"] == 1.0


def test_requirement_satisfaction_penalizes_invalid_recommendations():
    world = MetricsWorld()
    request = TaskRequest(destination="hitec", budget_minor=6500, max_distance_meters=1000)
    score, detail = requirement_satisfaction(world, request,
        {"status": "OK", "ranking": ["P1", "P2"]})
    assert score < 1.0
    assert detail["constraint_valid"] == 1
    assert detail["constraint_candidates"] == 2


def test_correct_empty_result_gets_full_requirement_satisfaction():
    world = MetricsWorld()
    request = TaskRequest(destination="unknown-area")
    score, detail = requirement_satisfaction(world, request,
        {"status": "NO_AVAILABILITY", "ranking": []})
    assert score == 1.0
    assert detail["constraint_expected"] == 0
