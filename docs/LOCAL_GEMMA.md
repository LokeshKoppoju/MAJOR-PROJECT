> Earlier module notes. See [current architecture](FINAL_ARCHITECTURE.md) and [setup](DEPLOYMENT_GUIDE.md) for this release.

# Optional local Gemma on Windows

Run the parking applications normally even if the model process is not running.
Direct search, booking, sandbox payment, and QR access do not use Gemma. A
configured but unreachable model makes live AI planning unavailable rather
than silently substituting test inference. The normal parking UI remains
available. `deterministic_test` is a separate, explicitly labeled test mode.

## Configure an existing llama.cpp build and your GGUF

1. Obtain a llama.cpp build that supports your exact Gemma GGUF and its
   chat template. Neither the executable nor Gemma weights are bundled with
   ParkFlow. The project slot defaults to the `gemma-4-e4b-it` alias; the
   selected weight file and its quantization must be verified on your machine.
2. Generate a new model-only key using
   `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Put it on
   one line in a private text file outside the project (restrict access to
   your Windows account). Do not paste it into chat or commit it.
3. In a separate PowerShell window start the server bound to your own machine:

   ```powershell
   & "C:\path\to\llama-server.exe" -m "C:\path\to\your-gemma.gguf" --host 127.0.0.1 --port 8080 --alias gemma-4-e4b-it --api-key-file "C:\private\parkflow-model.key"
   ```

   See the [official llama.cpp server documentation](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md).
   Do not expose this endpoint on a public interface.
4. In ParkFlow's existing private `.env`, preserve the separate service
   secrets and set the following. Replace the placeholder with the key from
   your private file.

   ```dotenv
   GEMMA_MODE=local
   GEMMA_BASE_URL=http://127.0.0.1:8080/v1
   GEMMA_MODEL=gemma-4-e4b-it
   GEMMA_API_KEY=YOUR_PRIVATE_MODEL_KEY
   ```

   The local URL must use a literal loopback address, an explicit port,
   and the `/v1` path. Use `GEMMA_TIMEOUT_SECONDS` in the range 1–120
   only if measured latency warrants a different value.
5. Check the authenticated model list, real completion, and planning-only
   schema contract from the ParkFlow root:

   ```powershell
   .\.venv\Scripts\python.exe scripts\verify_gemma_bridge.py --supervisor-contract
   .\scripts\start_all.ps1
   ```

   A passing planning probe does not perform a booking, payment, or gate
   command. The gateway's lightweight model status checks only advertised
   identity and never claims inference or GPU verification. The project
   also retains the separate authenticated Kaggle HTTPS and Windows-loopback
   SSH modes documented in the existing Kaggle runbook.
