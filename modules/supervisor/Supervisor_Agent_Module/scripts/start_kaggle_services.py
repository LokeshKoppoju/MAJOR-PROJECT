#!/usr/bin/env python3
"""OPTIONAL standalone Kaggle Supervisor smoke-test harness (NOT integrated ParkFlow deployment).

The canonical integrated setup runs ONLY the model in Kaggle via kaggle/serve_gemma.py.
Do not run this helper concurrently with the integrated model server.

Launch the existing llama.cpp Gemma server and frozen Supervisor API in Kaggle.

This script does not install packages, rebuild llama.cpp, modify the frozen Supervisor
logic, call the Agent Safety Layer, or execute parking tools. It only wires the existing
LlamaCppHTTPAdapter to the local llama-server OpenAI-compatible endpoint.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

MODEL_REF = os.getenv("GEMMA_HF_MODEL", "google/gemma-4-E4B-it-qat-q4_0-gguf:Q4_0")
MODEL_ALIAS = os.getenv("LLAMA_CPP_MODEL", "gemma-4-e4b-it")
LLAMA_HOST = "127.0.0.1"
LLAMA_PORT = int(os.getenv("LLAMA_CPP_PORT", "8080"))
SUPERVISOR_HOST = "127.0.0.1"
SUPERVISOR_PORT = int(os.getenv("SUPERVISOR_PORT", "8040"))
WORKING_ROOT = Path(os.getenv("KAGGLE_WORKING_DIR", "/kaggle/working"))
MODULE_ROOT = Path(__file__).resolve().parents[1]
STARTED_PROCESSES: list[subprocess.Popen] = []


def find_llama_server() -> Path:
    explicit = os.getenv("LLAMA_SERVER_BIN")
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if p.is_file() and os.access(p, os.X_OK):
            return p
        raise FileNotFoundError(f"LLAMA_SERVER_BIN is not an executable file: {p}")

    # The current Kaggle session used a nested clone path; include it first, then
    # common shallower layouts, then search only the working directory.
    candidates = [
        WORKING_ROOT / "llama.cpp" / "llama.cpp" / "llama.cpp" / "build" / "bin" / "llama-server",
        WORKING_ROOT / "llama.cpp" / "llama.cpp" / "build" / "bin" / "llama-server",
        WORKING_ROOT / "llama.cpp" / "build" / "bin" / "llama-server",
        Path.cwd() / "llama.cpp" / "build" / "bin" / "llama-server",
    ]
    for p in candidates:
        if p.is_file() and os.access(p, os.X_OK):
            return p.resolve()

    if WORKING_ROOT.exists():
        for p in WORKING_ROOT.rglob("llama-server"):
            if p.is_file() and p.parent.name == "bin" and p.parent.parent.name == "build" and os.access(p, os.X_OK):
                return p.resolve()
    raise FileNotFoundError(
        "Could not find build/bin/llama-server under /kaggle/working. "
        "Set LLAMA_SERVER_BIN to the full path of the already-built llama-server binary."
    )


def port_is_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, port)) == 0


def wait_for_health(url: str, process: subprocess.Popen, log_path: Path, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    last_error = "not ready"
    while time.monotonic() < deadline:
        rc = process.poll()
        if rc is not None:
            tail = ""
            try:
                tail = log_path.read_text(errors="replace")[-6000:]
            except OSError:
                pass
            raise RuntimeError(f"Service exited with code {rc}. Log tail:\n{tail}")
        try:
            with urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
                last_error = f"HTTP {response.status}"
        except HTTPError as exc:
            last_error = f"HTTP {exc.code}"
        except (URLError, TimeoutError, OSError) as exc:
            last_error = type(exc).__name__
        time.sleep(2)
    tail = ""
    try:
        tail = log_path.read_text(errors="replace")[-6000:]
    except OSError:
        pass
    raise TimeoutError(f"Timed out waiting for {url}; last result: {last_error}. Log tail:\n{tail}")


def spawn(command: list[str], cwd: Path, env: dict[str, str], log_path: Path) -> subprocess.Popen:
    with log_path.open("ab", buffering=0) as log:
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    STARTED_PROCESSES.append(process)
    return process


def main() -> int:
    for port, service in ((LLAMA_PORT, "llama-server"), (SUPERVISOR_PORT, "Supervisor")):
        if port_is_open("127.0.0.1", port):
            raise RuntimeError(
                f"Port {port} is already occupied; stop the existing {service} process or set a different port. "
                "This launcher deliberately does not kill unknown processes."
            )

    llama_bin = find_llama_server()
    log_dir = Path("/tmp")
    llama_log = log_dir / "gemma_llama_server.log"
    supervisor_log = log_dir / "gemma_supervisor.log"

    llama_command = [
        str(llama_bin),
        "-hf", MODEL_REF,
        "-ngl", "all",
        "--reasoning", "off",
        "-c", os.getenv("GEMMA_CONTEXT_SIZE", "4096"),
        "--host", LLAMA_HOST,
        "--port", str(LLAMA_PORT),
        "--alias", MODEL_ALIAS,
    ]
    base_env = os.environ.copy()
    print(f"Starting Gemma server with: {llama_bin}")
    print(f"Model: {MODEL_REF} | alias: {MODEL_ALIAS} | endpoint: http://{LLAMA_HOST}:{LLAMA_PORT}/v1")
    llama_proc = spawn(llama_command, llama_bin.parent.parent.parent, base_env, llama_log)
    Path("/tmp/gemma_llama_server.pid").write_text(str(llama_proc.pid))
    wait_for_health(f"http://{LLAMA_HOST}:{LLAMA_PORT}/health", llama_proc, llama_log, timeout=360)
    print(f"Gemma server ready (PID {llama_proc.pid}). Log: {llama_log}")

    supervisor_env = os.environ.copy()
    supervisor_env.update({
        "SUPERVISOR_BACKEND": "llama_cpp",
        "LLAMA_CPP_BASE_URL": f"http://{LLAMA_HOST}:{LLAMA_PORT}/v1",
        "LLAMA_CPP_MODEL": MODEL_ALIAS,
        "LLAMA_CPP_TIMEOUT_SECONDS": os.getenv("LLAMA_CPP_TIMEOUT_SECONDS", "90"),
        "LLAMA_CPP_ALLOW_REMOTE": "0",
    })
    supervisor_command = [
        sys.executable, "-m", "uvicorn", "supervisor.main:app",
        "--host", SUPERVISOR_HOST, "--port", str(SUPERVISOR_PORT),
    ]
    supervisor_proc = spawn(supervisor_command, MODULE_ROOT, supervisor_env, supervisor_log)
    Path("/tmp/gemma_supervisor.pid").write_text(str(supervisor_proc.pid))
    wait_for_health(
        f"http://{SUPERVISOR_HOST}:{SUPERVISOR_PORT}/health",
        supervisor_proc,
        supervisor_log,
        timeout=60,
    )
    print(f"Supervisor ready (PID {supervisor_proc.pid}). Log: {supervisor_log}")

    print("\nConnected services are running locally:")
    print(f"  llama.cpp OpenAI-compatible API: http://{LLAMA_HOST}:{LLAMA_PORT}/v1")
    print(f"  Supervisor health:                http://{SUPERVISOR_HOST}:{SUPERVISOR_PORT}/health")
    print(f"  Supervisor Swagger:               http://{SUPERVISOR_HOST}:{SUPERVISOR_PORT}/docs")
    print("  Planning endpoint:                POST /api/v1/supervisor/plan")
    print("\nNo module test suite was run. This starts the existing model adapter + Supervisor only; it does not execute parking tools.")
    print("Logs: /tmp/gemma_llama_server.log and /tmp/gemma_supervisor.log")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Only stop children launched by this invocation; no scanning/killing
        # by name or port. In particular never kill the canonical model server.
        for process in reversed(STARTED_PROCESSES):
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=8)
                except subprocess.TimeoutExpired: process.kill()
        print(f"STARTUP FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)
