from types import SimpleNamespace

from scripts import start_services as launcher


def test_initial_facilities_are_seeded_before_concurrent_health_gates(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "RUNTIME", tmp_path)
    monkeypatch.setattr(launcher, "PMS", tmp_path / "pms")
    events = []

    class Process:
        def __init__(self, name):
            self.name = name
            self.returncode = None

    conf = {
        "PARKFLOW_SERVICE_SECRET": "s" * 48,
        "NETWORK_CREDENTIAL_SECRET": "n" * 48,
    }
    supervisor = launcher.Supervisor(conf)
    supervisor.private = {"APP_ENV": "development"}
    supervisor.facilities = {
        "PARK-003": SimpleNamespace(
            parking_id="PARK-003", name="Site 3", address="Test", latitude=17.4,
            longitude=78.4, hourly_price=40, port=8103, payload=lambda: "{}"),
        "PARK-004": SimpleNamespace(
            parking_id="PARK-004", name="Site 4", address="Test", latitude=17.5,
            longitude=78.5, hourly_price=45, port=8104, payload=lambda: "{}"),
    }

    def seed(_cwd, env, *_args):
        events.append(("seed", env["FACILITY_ID"]))

    def command(title, _cwd, _env, _module, port, *, wait=True):
        events.append(("spawn", title, port, wait))
        return Process(title)

    def health(title, port, _proc):
        events.append(("health", title, port))

    supervisor.seed = seed
    supervisor.command = command
    supervisor.wait_healthy = health
    supervisor.start_initial_facilities()

    seed_positions = [i for i, event in enumerate(events) if event[0] == "seed"]
    spawn_positions = [i for i, event in enumerate(events) if event[0] == "spawn"]
    health_positions = [i for i, event in enumerate(events) if event[0] == "health"]
    assert len(seed_positions) == len(spawn_positions) == len(health_positions) == 2
    assert max(seed_positions) < min(spawn_positions)
    assert max(spawn_positions) < min(health_positions)
    assert all(event[3] is False for event in events if event[0] == "spawn")
