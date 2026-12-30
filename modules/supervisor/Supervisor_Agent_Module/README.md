> **Integrated deployment note (5 Nov 2026):** The ParkFlow Windows gateway imports this Supervisor as a library. It does **not** require a separate Supervisor HTTP service. The module-local API and `scripts/start_kaggle_services.py` (8080/8040) are standalone smoke-test utilities only. The canonical Kaggle deployment serves the owner's uploaded GGUF on model-only port 8081; see the root `PARKFLOW_KAGGLE_GEMMA_RUNBOOK.md`. Older test counts in this module's documents are historical, not current release evidence.

# Smart Parking — Supervisor Agent

Standalone Supervisor planning module for the Smart Parking project. This module converts a natural-language request into a strict, structured **proposal**: intent, extracted slots, missing information, follow-up questions, and an ordered proposed-tool workflow.

> **Safety boundary:** This module does not execute tools, access a parking database, create/cancel bookings, verify payment, authorize gates, or make final availability decisions. Its output is untrusted. `READY_FOR_SAFETY_REVIEW` means only that the plan is structurally complete enough for the separate frozen Agent Safety Layer to review.

## What is included

- `DeterministicMockAdapter`: repeatable local development without an LLM, GPU, or network.
- `LlamaCppHTTPAdapter`: optional adapter for an already-running llama.cpp OpenAI-compatible chat-completions endpoint. It does not download or load a model.
- Strict proposal and slot schemas; unknown fields, invalid enum values, malformed JSON, duplicate JSON keys, oversized outputs, and invalid timestamps fail closed.
- Deterministic intent-conflict handling and missing-information questions.
- Duration-to-end-time derivation only when an explicit timezone-aware start time exists.
- Ordered proposed workflows for search, slot-status checks, booking, booking cancellation, reservation lookup, and hold confirmation.
- Explicit confirmation/preconditions on proposed write steps.
- A blocker when hard search constraints such as powertrain or parking features cannot be represented by the current frozen Agent Safety Layer tool schema. They are never silently discarded.
- FastAPI endpoints for health and planning only.
- Adversarial/regression test suite.

## Architecture

```text
User message + app-provided context
                 |
                 v
          Model adapter
       (mock now; Gemma later)
                 |
                 v
     Strict proposal validation
                 |
                 v
       Supervisor planning core
        /        |          \
 clarification   ordered     blocked if a
 questions      proposals   hard constraint
                            cannot be carried
                 |
                 v
    Separate Agent Safety Layer
     (not called by this module)
                 |
                 v
       PMS / Network / etc.
```

The future Gemma output is not trusted merely because it is JSON. It must pass the same strict validation, and the independent Agent Safety Layer must still validate the proposed action and authorization. A Supervisor-generated confirmation flag is **not** a signed user-confirmation receipt.

## Run locally on Windows PowerShell

Open PowerShell in this folder:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pytest -q
```

Start the mock-backed API:

```powershell
$env:SUPERVISOR_BACKEND = "mock"
uvicorn supervisor.main:app --host 127.0.0.1 --port 8040
```

Open Swagger at `http://127.0.0.1:8040/docs` or health at `http://127.0.0.1:8040/health`.

Example request body for `POST /api/v1/supervisor/plan`:

```json
{
  "message": "Find parking near Gachibowli for my SUV for 2 hours",
  "context": {
    "start_time": "2026-10-26T10:00:00+05:30"
  },
  "request_id": "demo-search-01"
}
```

The mock adapter derives `end_time` as `2026-10-26T12:00:00+05:30`. The returned call is still a proposal, not an executed search.

## Optional llama.cpp adapter

This is an adapter hook, **not a model installation**. First run a llama.cpp server that exposes the OpenAI-compatible endpoint `/v1/chat/completions`. By default the adapter only accepts loopback endpoints.

```powershell
$env:SUPERVISOR_BACKEND = "llama_cpp"
$env:LLAMA_CPP_BASE_URL = "http://127.0.0.1:8080/v1"
$env:LLAMA_CPP_MODEL = "your-loaded-model-name"
uvicorn supervisor.main:app --host 127.0.0.1 --port 8040
```

For a remote endpoint, set `LLAMA_CPP_ALLOW_REMOTE=1`; remote access requires HTTPS and `LLAMA_CPP_API_KEY`. Keep tokens in environment/secrets storage, never in source control or user-visible prompts. Do not expose the Supervisor API publicly without configuring a strong `SUPERVISOR_SERVICE_TOKEN` (32+ bytes) and TLS at the deployment boundary. Local development binds to loopback by default.

Gemma 4 E4B-IT is **not loaded or connected in this build**. Model file selection, Kaggle GPU loading, quantization settings, and Kaggle-to-service networking are later tasks.

## Important contract limitation

The current frozen Agent Safety Layer schema for `search_parking` only accepts `origin`, `vehicle_type`, `start_time`, and `end_time`. It cannot yet carry `powertrain_code` or `required_features`. If a request includes hard constraints such as electric powertrain or covered parking, the Supervisor returns `BLOCKED_UNSUPPORTED_CONSTRAINTS` and emits no tool calls. Update the Safety Layer contract and its tests before integration; do not drop those constraints.

Also note that the mock model intentionally does **not** infer relative timestamps such as “tomorrow at 6 PM.” Supply timezone-aware ISO-8601 values through app context/user input, or add a deterministic time-normalization component with explicit timezone and “now” inputs before enabling natural-language date interpretation.

## Tests

Run all tests:

```powershell
python -m pytest -q
```

The tests include malformed/malicious model output, duplicate JSON keys, extra fields, prompt-injection-like requests, conflicting intent, invalid context, timestamp errors, duration conflicts, unsupported hard constraints, adapter endpoint restrictions, ordered write workflows, and API contract checks.

## Current status

See [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md). This is the first standalone Supervisor implementation. It has no real tool execution and no production integrations.
