> **Canonical procedure:** See the root [PARKFLOW_KAGGLE_GEMMA_RUNBOOK.md](../PARKFLOW_KAGGLE_GEMMA_RUNBOOK.md). It describes the supported model-only Kaggle deployment, authenticated completion test, optional strict Supervisor probe, and one-versus-two T4 benchmark procedure. Other module-local launchers are standalone test harnesses, not the integrated Windows stack.

# Real Gemma GGUF serving from Kaggle (optional deployment)

Only model inference runs on Kaggle. All three web apps, PMS×2, Network, PAC and trusted agent executor remain on Windows localhost. The notebook's `/kaggle/input/` model directory is not accessible from Windows.

1. In Kaggle notebook settings, enable **GPU** and **Internet** (if model/build downloads need it).
2. Find your real `*.gguf` under `/kaggle/input/` and confirm its exact model family, file size and whether a multimodal projector is required. Do not guess or use different downloaded weights.
3. Build an appropriate recent upstream [llama.cpp](https://github.com/ggml-org/llama.cpp) `llama-server` with CUDA support. Confirm its supported flags with `llama-server --help` (server options change).
4. Set notebook-only environment variables `GEMMA_GGUF_PATH` and `GEMMA_API_KEY` (a strong random token). Run `python kaggle/serve_gemma.py start` after building; `status` and `stop` work only for its owned process. The script uses **Kaggle 127.0.0.1:8081**, not public `0.0.0.0`.
5. Inside Kaggle, send authenticated GET `http://127.0.0.1:8081/v1/models` and POST `http://127.0.0.1:8081/v1/chat/completions` requests, using the true advertised model ID. A 200 from `/health` alone does not prove inference.
6. If you have a trusted reachable SSH bastion, independently provision SSH identities, pin its host key and configure `kaggle/start_ssh_reverse_bridge.py`. Keep the forwarded listener bound to bastion loopback. On Windows start `scripts/windows_gemma_ssh_bridge.ps1` to forward the model endpoint to Windows `127.0.0.1:18081`; never expose it publicly.
7. Set on Windows `.env` `GEMMA_MODE=kaggle_ssh`, `GEMMA_BASE_URL=http://127.0.0.1:18081/v1`, `GEMMA_MODEL=the-actual-model-id` and `GEMMA_API_KEY=same-private-key`. Restart the ParkFlow gateway. Run `.venv\Scripts\python.exe scripts\verify_gemma_bridge.py` **on Windows**.
8. Validate an actual application assistant request, e.g. a PMS slot-status query, and inspect the agent run in the admin portal. The model **may only propose** actions; Safety and the executor must validate and recheck before any side effect.

**No Kaggle GPU, model files, SSH bastion, or bearer key is included in the released ZIP.** The bridge is an optional integration contract; it has not been exercised on a live Kaggle session here. Default `deterministic_test` is labelled test inference and does not claim real Gemma. Kaggle sessions may expire, and the model must degrade transparently without breaking normal parking booking.
