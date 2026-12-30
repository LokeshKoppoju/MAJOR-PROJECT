"""Run the existing seven-service supervisor plus independent loopback-host edges."""
import fcntl
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys

from dotenv import dotenv_values

from deployment.health import EDGES
from scripts.config_check import KEYS, validate
from scripts.start_services import ROOT, RUNTIME, STOP, Supervisor, ensure_ports_free

CONFIG = Path("/run/secrets/parkflow_config")
EDGE_BIND = "0.0.0.0" if os.getenv("PARKFLOW_CONTAINER_EDGE_BIND") == "1" else "127.0.0.1"


def staging_config(file=CONFIG):
    if not file.is_file():
        raise RuntimeError("Staging secret mount missing")
    supplied = dotenv_values(file, interpolate=False)
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "PYTHONDONTWRITEBYTECODE",
                                             "PYTHONUNBUFFERED") if key in os.environ}
    env.update({key: supplied.get(key) or "" for key in KEYS})
    refund_mode=supplied.get("PARKFLOW_SANDBOX_REFUNDS", "false")
    if refund_mode not in {"true", "false"}:
        raise RuntimeError("PARKFLOW_SANDBOX_REFUNDS must be true or false")
    env["PARKFLOW_SANDBOX_REFUNDS"]=refund_mode
    env.update({
        "APP_ENV": "development", "ENABLE_DEV_AUTH": "true",
        "ENABLE_BACKGROUND_WORKER": "true", 
        "PMS_ALLOW_INSECURE_HTTP": "true", "PMS_ALLOW_LOCAL_DESTINATIONS": "true",
        "NETWORK_URL": "http://127.0.0.1:8010", "PAC_URL": "http://127.0.0.1:8003",
        "APP_DATABASE": str(RUNTIME / "users.sqlite"),
        "BARRIER_CONTROLLER_URL": "http://127.0.0.1:8000",
        "GEMMA_MODE": "deterministic_test", "PAYMENT_MOCK_RESULT": "success",
    })
    if supplied.get("APP_ENV") not in {None, "", "development"}:
        raise RuntimeError("This bundle is restricted staging; production configuration is not accepted")
    if supplied.get("GEMMA_MODE") not in {None, "", "deterministic_test"}:
        raise RuntimeError("This staging bundle requires deterministic_test and no remote model credentials")
    if os.getenv('PARKFLOW_DISTRIBUTED_STAGE') == '1':
        from scripts.agent_setup import connections
        env.update(connections(Path('/run/secrets/agent_profile'), container=True))
        env['AGENT_ALLOW_SIMULATION']='true'
    errors = validate(env)
    if errors:
        raise RuntimeError("Invalid staging service configuration: " + "; ".join(errors))
    return env


class StagingSupervisor(Supervisor):
    def command(self, title, cwd, env, module, port):
        super().command(title, cwd, env, module, port)
        if title != "admin":
            return
        for mode, (edge_port, _) in EDGES.items():
            edge_name = "edge-" + mode
            log = (RUNTIME / "logs" / (edge_name + ".log")).open("ab")
            self.logs.append(log)
            args = [sys.executable, "-m", "uvicorn", "deployment.edge:app", "--host", EDGE_BIND,
                    "--port", str(edge_port), "--no-proxy-headers", "--no-access-log",
                    "--limit-concurrency", "64"]
            # These HTTP edge processes never receive private service keys.
            public_env = {k: v for k, v in self.conf.items() if k in {"PATH", "LANG", "LC_ALL", "PYTHONDONTWRITEBYTECODE",
                                                                     "PYTHONUNBUFFERED"}}
            proc = subprocess.Popen(args, cwd=ROOT, env={**public_env, "PARKFLOW_EDGE": mode},
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            self.children[edge_name] = proc
            self.save_state()
            self.wait_healthy(edge_name, edge_port, proc)
            print(f"{mode} staging edge healthy on port {edge_port}", flush=True)


def main():
    if os.geteuid() == 0 or os.getegid() == 0:
        raise RuntimeError("Staging must run as a non-root UID and GID")
    os.umask(0o077)
    config = staging_config()
    ensure_ports_free(True)
    for port, _ in EDGES.values():
        with socket.socket() as sock:
            sock.settimeout(.3)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError("A staging edge port is occupied")
    RUNTIME.mkdir(exist_ok=True)
    # Prevent two isolated Compose projects from opening the same database set.
    lock_path = RUNTIME / "staging.lock"
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "wb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("This staging runtime directory is already in use") from exc
        _serve(config)
    return 0


def _serve(config):
    STOP.unlink(missing_ok=True)
    supervisor = StagingSupervisor(config)
    def on_term(_signum, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, on_term)
    try:
        supervisor.start(True)
    except KeyboardInterrupt:
        print("Stopping staging services...", flush=True)
    finally:
        supervisor.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"Staging startup failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
