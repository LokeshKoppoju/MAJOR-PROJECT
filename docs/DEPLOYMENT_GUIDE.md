# Running ParkFlow

## Windows 11, PowerShell 5.1, Python 3.12 and Docker Desktop

Extract to a new, short path such as D:\ParkFlow. Open the folder containing requirements.txt, application and scripts. Leave any earlier installation and its databases untouched. Start Docker Desktop and wait until it reports running. Ports 8000–8003, 8010, 3001, 3002, 55432 and 56379 must be free. Neither a Linux distribution for interactive use nor a new model download is required for this Windows profile.

Run the following from the project root. The full executable path works when the command name is absent from PATH. Bypass applies only to this reviewed script process.

```powershell
& "$PSHOME\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Agents
```

The script creates a project virtual environment, installs runtime and agent dependencies, creates .env only when absent, creates a separate runtime_data/agents.env once, starts the private PostgreSQL and Redis services, migrates agent tables and launches nine workers plus the original services. A new install uses explicit deterministic test decisions. Keep both private configuration files and the associated database volumes together. Never regenerate credentials for a populated database. The earlier standalone Docker test containers are separate.

For an installation that already has a configured virtual environment, the equivalent Python path avoids PowerShell script policy entirely.

```powershell
python -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt -r deployment/requirements-agents.txt
if (!(Test-Path .env)) { & $py -m scripts.init_local_env }
& $py -m scripts.agent_setup --up
& $py -m scripts.start_services --agents
```

Use the first two installation commands only for setup. To run without distributed workers, leave AGENT_PLATFORM_ENABLED false and use `python -m scripts.start_services` inside the project environment. That path does not exercise independent agents.

| Surface | Address | First access |
|---|---|---|
| Customer | http://127.0.0.1:8000 | Register a customer, sign in and add a car |
| Agency | http://127.0.0.1:3001 | Request agency registration or sign in with approved staff membership |
| Administrator | http://127.0.0.1:3002 | Provision an operator locally in a second terminal |

```powershell
& .\.venv\Scripts\python.exe -m scripts.create_operator
```

Supply a new email and password at the private prompts. There is no default admin password. Approve agency requests in the admin portal. For an existing active agency, run `python -m scripts.provision_agency_staff --agency AGENCY_ID --role manager` using the project Python.

## Connect the existing Gemma session

Use the already running authenticated llama.cpp endpoint. The default model target is Gemma 4 E4B-IT GGUF Q4_0. For another loaded variant set GEMMA_MODEL to the exact advertised alias. Never identify a model from a natural-language reply alone. No change to the existing Kaggle build or quantization is required.

1. Stop the launcher with Ctrl+C. Edit the private .env locally. Set GEMMA_MODE to kaggle, GEMMA_BASE_URL to the current HTTPS base ending in /v1, GEMMA_MODEL to the advertised name and GEMMA_API_KEY to the private bearer value. Keep AGENT_ALLOW_SIMULATION false for live operation. Leave GEMMA_PARALLEL at 1 initially. Do not paste secrets or private URLs into chat.
2. If the server is on this computer choose local with an authenticated literal loopback HTTP endpoint ending in /v1. The separate kaggle_ssh option uses the configured local port 18081. Use exactly one transport. Check the endpoint after any Kaggle restart.
3. Run the contract check once and start the same application again. The check uses the model list, a short completion and a structured read proposal. It performs no booking.

```powershell
& .\.venv\Scripts\python.exe -m scripts.verify_gemma_bridge --supervisor-contract
& .\.venv\Scripts\python.exe -m scripts.start_services --agents
```

If the model is offline, use manual Find Parking and Bookings. Only the explicit test configuration uses simulated decisions. No production data should be sent to an unmanaged endpoint.

## Demonstration and shutdown

Ask “Find parking in Hyderabad tomorrow evening”, then “6 PM”, “two hours” and “my car”. Choose a returned facility and a PMS slot. Review the hold, confirm using the button, review and confirm sandbox payment separately, then retrieve the QR. A chat reply of “yes” cannot submit an approval. Use the agency scanner only during the applicable entry window. Inspect the worker and model panels in Admin. An empty newly seeded site may need 30 minutes of stable inventory or seven complete days before forecasts are available. Queue estimates need an operator-supplied lane count and per-lane completions per hour in PARKFLOW_QUEUE_CONFIG. Leave it unset without validated rates.

Ctrl+C stops application processes. Preserve Docker volumes and stop the private services separately.

```powershell
docker compose --env-file runtime_data/agents.env -f deployment/compose.agents.yaml stop
```

## Linux and Docker staging

Use Python 3.12 with the same modules. For restricted container staging follow [the base setup](../deployment/README.md) to create a non-root host environment, private directory and dedicated deterministic configuration. Use a new profile for this staging project. After setting the variables in that guide, run the following from the root. Compose must support the !reset merge tag.

```sh
python -m scripts.agent_setup
export PARKFLOW_AGENT_PROFILE="$PWD/runtime_data/agents.env"
docker compose -p parkflow-stage --env-file "$PARKFLOW_AGENT_PROFILE" -f deployment/compose.yaml -f deployment/compose.agents.yaml -f deployment/compose.distributed.yaml up -d --build --wait
```

The overlay removes host database ports. Check the three loopback edges on 18000, 13001 and 13002 and their /health routes. The operator readiness check is GET /api/admin/readiness. The image runs the existing service supervisor, gateways, workers, embedded Safety and ML evaluation. PostgreSQL and Redis use separate persistent volumes. Gemma stays outside the stack. The restricted container accepts deterministic test mode only. Compose has not been run in this workspace.

## Migrations, backup and rollback

The launcher applies additive gateway, PMS and agent schema changes. The agent installer is `python -m application.agent_platform.migrate` when AGENT_DATABASE_URL is already configured in the process. The --agents launcher sets this automatically. Avoid running the bare installer without that configuration, which targets local SQLite. Use a single writer during migration. Existing monetary columns remain available alongside new integer paisa columns.

Stop every writer and follow [SQLite backup and offline restore](BACKUP_AND_RECOVERY.md). Save the two private configuration files separately in protected storage. Back up PostgreSQL from a trusted host with pg_dump in custom format to an encrypted volume. Use pg_restore into a new empty database and confirm task/outbox consistency before opening a fresh Redis namespace. Never blindly replay a payment or command. Restore the previous release and its matching offline snapshot as a unit if migration fails. PostgreSQL and Redis volumes are outside the SQLite backup tool. See [model rollback](MODEL_DEPLOYMENT.md) for model-only changes.

## Production boundary

The local and restricted staging launchers reject production. Keep development authentication internal. Before publishing, implement and validate independent service identities, durable migrations, restricted managed PostgreSQL and Redis, TLS, protected ingress, secrets management, operator MFA, provider settlement, hardware commissioning, telemetry retention, load tests and a restore drill. This ZIP has no public deployment target.

## Validation on the target machine

Check that Docker assigned only the two private host ports for the local profile. The operator agent panel should show one live worker per role. A complete search should produce a supervisor, search, availability and recommendation trace under a common root. Select a card and verify that the booking appears only after an explicit confirmation. A payment should need a separate review. If the operator panel shows deterministic decisions, check the active .env and restart all workers before evaluating language quality.

For current forecast telemetry select an existing site in the Agency view. The admin model panel distinguishes external test errors from matched local errors. Do not present an unobserved queue as zero minutes or a public benchmark as local performance.
