# Kaggle: connect the existing Supervisor to Gemma 4

This companion adds only a launcher and instructions. The frozen Supervisor code is unchanged; its existing `LlamaCppHTTPAdapter` speaks to llama.cpp's OpenAI-compatible `/v1/chat/completions` endpoint.

## Preconditions

- The llama.cpp CUDA build already exists in `/kaggle/working` and includes `build/bin/llama-server`.
- The Gemma GGUF was previously downloaded/loaded successfully in this Kaggle runtime.
- This notebook session has a GPU runtime enabled.

## Start

1. Upload this ZIP to Kaggle (or attach it as a notebook input), then extract it to `/kaggle/working` so the folder `/kaggle/working/Supervisor_Agent_Module` exists.
2. Run these cells. Replace the input ZIP path only if Kaggle assigned a different path.

```python
!pip install -r /kaggle/working/Supervisor_Agent_Module/requirements.txt
```

```python
%cd /kaggle/working/Supervisor_Agent_Module
!python scripts/start_kaggle_services.py
```

The launcher finds the existing compiled `llama-server`, starts the model at `127.0.0.1:8080` with reasoning disabled, then starts Supervisor at `127.0.0.1:8040` with `SUPERVISOR_BACKEND=llama_cpp`. Both services are loopback-only; no public tunnel is opened. The model is named `gemma-4-e4b-it` in API requests.

If the executable cannot be found, set `LLAMA_SERVER_BIN` to the exact existing binary path before launching, e.g.:

```python
import os
os.environ["LLAMA_SERVER_BIN"] = "/kaggle/working/llama.cpp/llama.cpp/llama.cpp/build/bin/llama-server"
```

If ports 8080 or 8040 are already occupied, the launcher stops rather than killing an unknown process. Stop the old processes or choose different ports through `LLAMA_CPP_PORT` / `SUPERVISOR_PORT` before launch.

## One connected planning request

This is a new model-to-Supervisor integration call, not a rerun of the previously completed module test suites. It checks one request through Gemma, then the Supervisor's existing strict JSON/Pydantic validation and planning core. It does **not** call the Safety Layer or execute a booking.

```python
import json
from urllib.request import Request, urlopen

payload = {
    "message": "I want to book parking slot A01",
    "context": {},
    "request_id": "gemma-supervisor-smoke-001"
}
req = Request(
    "http://127.0.0.1:8040/api/v1/supervisor/plan",
    data=json.dumps(payload).encode(),
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urlopen(req, timeout=120) as response:
    print(json.dumps(json.load(response), indent=2))
```

The expected plan may ask for the missing facility, time interval, and registered vehicle details. That is correct: the Supervisor must not invent them. The response should report `adapter: "llama-cpp-http"` when the live adapter was used.

## Logs and stopping

- `/tmp/gemma_llama_server.log`
- `/tmp/gemma_supervisor.log`
- `/tmp/gemma_llama_server.pid`
- `/tmp/gemma_supervisor.pid`

To stop only these launched processes in a notebook cell:

```python
import os, signal
for p in ("/tmp/gemma_supervisor.pid", "/tmp/gemma_llama_server.pid"):
    try:
        pid = int(open(p).read().strip())
        os.kill(pid, signal.SIGTERM)
        print("Stopped", p, "PID", pid)
    except (OSError, ValueError) as exc:
        print("Could not stop", p, exc)
```

## Boundaries

- This connects Gemma to the Supervisor proposal generator only.
- The Supervisor never executes tools and does not call the Safety Layer in this stage.
- The model output remains untrusted and is rejected if it fails the existing strict contract.
- No previous module test suite has been rerun as part of this packaging step.
