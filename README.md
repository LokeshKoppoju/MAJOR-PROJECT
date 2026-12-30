# ParkFlow · smart parking with independent workers

**29 December 2026** · Local engineering release for Windows and Linux. Includes the Customer, Agency and Administrator applications, Network, 12 authoritative PMS instances, Safety, PAC simulator, nine independent worker roles and two pre-trained forecasting models.

## Windows quick start

Extract the full project into a new folder. Open PowerShell in the folder containing this file. With Python 3.12 available, run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\start.ps1
```

The first startup creates a virtual environment and local configuration, then populates the Hyderabad demonstration databases and starts all three portals. Keep the terminal running. To use the independent workers, start Docker Desktop and run `.\scripts\start.ps1 -Agents` instead. A fresh install uses deterministic test mode and sandbox payments. To use the integrated adaptive path, set `PARKFLOW_ORCHESTRATOR=adaptive` in the private `.env`. Configure a verified live Gemma endpoint before relying on model-driven planning. Real Razorpay Payment Links and an authenticated physical barrier-controller adapter are available through explicit provider configuration; neither is enabled by default. See the [V26 final consolidation guide](docs/PARKFLOW_V26_FINAL_CONSOLIDATION.md) for the unified architecture, integrations, research harness and deployment requirements.

See the [Hyderabad demo guide](docs/HYDERABAD_DEMO.md) for facility inventory and agency setup.

Visit [Customer](http://127.0.0.1:8000), [Agency](http://127.0.0.1:3001) or [Administrator](http://127.0.0.1:3002). Register a customer and add a vehicle. In a second terminal create an operator interactively with `.\.venv\Scripts\python.exe -m scripts.create_operator`. No shared default login exists.

Ask the assistant for parking in Hyderabad tomorrow evening. Reply with an arrival time, duration and vehicle. Select a returned facility and slot, approve the hold, approve sandbox payment separately and view the booking QR. A model response never grants consent. The facility's current PMS data always takes precedence over the forecast.

## Release map

| Directory | Role |
|---|---|
| application | Authenticated gateway, chat, narrow portal proxies and customer, agency and admin UI |
| application/agent_platform | Nine role contracts, worker processes, durable workflow state, messaging and shared model scheduling |
| modules/network | Parking Network and single active PMS codebase used for both facilities |
| modules/safety, modules/supervisor, modules/access | Policy contracts, planning, simulator and verification |
| modules/ml | Acquisition, training, validation, queueing, numeric model registry, monitoring support and controlled promotion |
| scripts, deployment, kaggle | Launchers, backups, integration harness, Docker profiles and shared inference helpers |
| docs, tests | API snapshots, evidence, operating procedures and regression suites |

Start with the [V26 final consolidation guide](docs/PARKFLOW_V26_FINAL_CONSOLIDATION.md), [implementation status](docs/IMPLEMENTATION_STATUS.md), [test evidence](docs/FINAL_TEST_REPORT.md), [security boundaries](docs/SECURITY_REPORT.md) and [remaining limitations](docs/KNOWN_LIMITATIONS.md). Historical release notes remain in the V20–V25 documents. Review [dataset sources](docs/DATA_PROVENANCE.md), [model comparisons and plots](docs/MODEL_BENCHMARK_REPORT.md), [queue assumptions](docs/QUEUEING_THEORY_METHODS.md) and [retraining](docs/MODEL_DEPLOYMENT.md). See [security boundaries](docs/SECURITY_REPORT.md) before staging.

This release has no public production approval. Standalone module folders may contain independent development instructions. Use the root launcher for integrated operation.

### Lara live voice

For continuous voice, interruption handling and Gemma-planned actions through the independent workers, see [Lara live voice setup](docs/LARA_LIVE_VOICE.md).
