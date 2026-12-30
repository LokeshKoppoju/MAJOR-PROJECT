> **Historical change inventory.** The current V26 merge and verification record is in [V26 Final Consolidation](PARKFLOW_V26_FINAL_CONSOLIDATION.md) and [V26 test evidence](FINAL_TEST_REPORT.md).

# Changes from the submitted source

Input archive SHA-256 `1c27e7ff30b6e5de3b9291049f88caf1d29ce687ea6ba7a02d0d677463a49d85`. The December 10 source archive was the working base. The previous independent-worker package supplied compatible QR, staging, portal and discovery improvements. Original uploads were preserved. The integrated launcher only starts the network-transport PMS. Legacy image recognition and the inactive duplicate PMS are excluded.

The original source had no trained forecast registry or durable nine-role orchestration. User-facing problems included incomplete follow-up handling, ambiguous temporal corrections and earlier dependence on form state. The current code uses session-scoped chat, revision checks, audited tool results, stamped previews and independent workers. Pricing migration adds integer columns while preserving old mapped values. See the architecture and test record for boundaries.

| File group | Purpose |
|---|---|
| application/agent_platform | SQL and stream orchestration, contracts, scheduler, gateway coordination and worker lifecycle |
| application/main, conversation_manager, integration and agent_runtime | Conversation, workflow dispatch, rate limits, approval binding and trusted execution |
| application/static, geometry, analytics_api and portal APIs | Live dashboards, selectable layout, tenant and model controls |
| modules/ml | Pinned data loading, forecasting, graph and queue methods, review controls and model artifacts |
| modules/network | PMS ledger and signal extraction, routing and truthful availability errors |
| modules/access, safety and supervisor | Access authority, policy contracts and model transport |
| scripts, deployment and kaggle | Local and staging configuration, launcher, environment checks, test helpers and model connection |
| tests and docs | Regression evidence, setup, module contracts and current release record |

## File inventory


### Added (117)

- `.dockerignore`
- `application/access_handoffs.py`
- `application/agent_handoffs.py`
- `application/agent_platform/__init__.py`
- `application/agent_platform/contracts.py`
- `application/agent_platform/gateway.py`
- `application/agent_platform/migrate.py`
- `application/agent_platform/scheduler.py`
- `application/agent_platform/store.py`
- `application/agent_platform/worker.py`
- `application/analytics_api.py`
- `application/geometry.py`
- `application/notification_api.py`
- `application/readiness_api.py`
- `application/static/parkflow-garage.webp`
- `application/static/parkflow-theme.css`
- `application/web_security.py`
- `deployment/Dockerfile`
- `deployment/README.md`
- `deployment/compose.agents.yaml`
- `deployment/compose.distributed.yaml`
- `deployment/compose.yaml`
- `deployment/edge.py`
- `deployment/health.py`
- `deployment/https_edge.py`
- `deployment/requirements-agents.txt`
- `deployment/requirements-staging.txt`
- `deployment/smoke.py`
- `deployment/staging.py`
- `docs/AGENT_COMMUNICATION_PROTOCOL.md`
- `docs/AGENT_FAILURE_RECOVERY.md`
- `docs/AGENT_MEMORY_DESIGN.md`
- `docs/AGENT_MONITORING.md`
- `docs/AGENT_REGISTRY.md`
- `docs/AGENT_TOOL_PERMISSION_MATRIX.md`
- `docs/API_RELEASE_NOTES.md`
- `docs/BACKUP_AND_RECOVERY.md`
- `docs/BASELINE_INVENTORY.txt`
- `docs/BASELINE_TEST_REPORT.md`
- `docs/CHANGES.md`
- `docs/DATASET_AUDIT.md`
- `docs/DATA_PREPROCESSING.md`
- `docs/DATA_PROVENANCE.md`
- `docs/DEPLOYMENT_DELIVERY.md`
- `docs/DEPLOYMENT_GUIDE.md`
- `docs/DEPLOYMENT_VERIFICATION.md`
- `docs/END_TO_END_TEST_REPORT.md`
- `docs/FAILURE_RECOVERY.md`
- `docs/FEATURE_ENGINEERING.md`
- `docs/FINAL_ARCHITECTURE.md`
- `docs/FINAL_TEST_REPORT.md`
- `docs/GEMMA_MODEL_GATEWAY.md`
- `docs/GNN_DATA_AND_GRAPH_DESIGN.md`
- `docs/HYBRID_MODEL_ARCHITECTURE.md`
- `docs/IMPLEMENTATION_ROADMAP.md`
- `docs/IMPLEMENTATION_STATUS.md`
- `docs/IN_APP_NOTIFICATIONS.md`
- `docs/KNOWN_ISSUES.md`
- `docs/KNOWN_LIMITATIONS.md`
- `docs/ML_EXPERIMENT_DESIGN.md`
- `docs/MODEL_BENCHMARK_REPORT.md`
- `docs/MODEL_DEPLOYMENT.md`
- `docs/MODEL_MONITORING.md`
- `docs/MODEL_SELECTION_REPORT.md`
- `docs/MULTI_AGENT_ARCHITECTURE.md`
- `docs/MULTI_AGENT_TEST_REPORT.md`
- `docs/QUEUEING_THEORY_METHODS.md`
- `docs/SECURITY_REPORT.md`
- `docs/SECURITY_TEST_REPORT.md`
- `docs/STAGING_WEB_SECURITY.md`
- `docs/SUPERVISOR_PLANNING_AND_REPLANNING.md`
- `docs/TESTED_DEPENDENCIES.txt`
- `docs/gateway.openapi.json`
- `docs/pms.openapi.json`
- `modules/access/Physical_Access_Control_Module/tests/test_registry_restart.py`
- `modules/ml/__init__.py`
- `modules/ml/data.py`
- `modules/ml/export.py`
- `modules/ml/features.py`
- `modules/ml/governance.py`
- `modules/ml/graph.py`
- `modules/ml/inference.py`
- `modules/ml/local.py`
- `modules/ml/portable.py`
- `modules/ml/queueing.py`
- `modules/ml/registry/approved.json`
- `modules/ml/registry/demand/demand-evaluation.png`
- `modules/ml/registry/demand/demand-histogram-c3370a595eb29825.json.gz`
- `modules/ml/registry/demand/demand.json`
- `modules/ml/registry/occupancy/occupancy-evaluation.png`
- `modules/ml/registry/occupancy/occupancy-graph_sage-ec5126b6f0b70a93.json.gz`
- `modules/ml/registry/occupancy/occupancy-graph_svr-7e5fcc07942be874.json.gz`
- `modules/ml/registry/occupancy/occupancy-histogram-0aa82ffde1e5ba46.json.gz`
- `modules/ml/registry/occupancy/occupancy.json`
- `modules/ml/requirements.txt`
- `modules/ml/train.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/money.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/sandbox_refunds.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/services/notification_worker.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/tests/test_money.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/tests/test_notification_worker.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/tests/test_sandbox_refunds.py`
- `scripts/agent_setup.py`
- `scripts/backup_runtime.py`
- `scripts/isolated_agent_test.py`
- `tests/test_access_handoffs.py`
- `tests/test_backup_runtime.py`
- `tests/test_deployment_flows.py`
- `tests/test_distributed_agents.py`
- `tests/test_distributed_gateway_integration.py`
- `tests/test_https_edge_tls.py`
- `tests/test_ml.py`
- `tests/test_notification_api.py`
- `tests/test_readiness_api.py`
- `tests/test_real_agent_store.py`
- `tests/test_release_scope_and_csp.py`
- `tests/test_staging_web_security.py`

### Modified (73)

- `.env.example`
- `MANIFEST.json`
- `README.md`
- `REVIEW_FIXES.md`
- `TEST_REPORT_MASTER.md`
- `VERIFICATION.md`
- `application/account_api.py`
- `application/agent_runtime.py`
- `application/conversation_manager.py`
- `application/integration.py`
- `application/main.py`
- `application/portal_server.py`
- `application/portals_api.py`
- `application/recommendations.py`
- `application/static/admin.html`
- `application/static/agency.html`
- `application/static/index.html`
- `docs/AGENTS_AND_HANDOFFS.md`
- `docs/ARCHITECTURE.md`
- `docs/CONVERSATIONAL_ASSISTANT_VERIFICATION.md`
- `docs/DELIVERY_REPORT.md`
- `docs/ENTITY_RELATIONSHIPS.md`
- `docs/LIMITATIONS.md`
- `docs/LOCAL_GEMMA.md`
- `docs/RELEASE_FILES.md`
- `modules/access/Physical_Access_Control_Module/app/core.py`
- `modules/access/Physical_Access_Control_Module/app/main.py`
- `modules/access/Physical_Access_Control_Module/tests/test_access_control.py`
- `modules/access/Physical_Access_Control_Module/tests/test_failure_window.py`
- `modules/access/Physical_Access_Control_Module/tests/test_persistence.py`
- `modules/access/Physical_Access_Control_Module/tests/test_reconciliation.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/README.md`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/adapters.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/config.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/database.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/main.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/models.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/reporting.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/schemas.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/services/parking_service.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/docs/API_GUIDE.md`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/docs/ARCHITECTURE.md`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/docs/IMPLEMENTATION_CHECKLIST.md`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/docs/NETWORK_HTTP_TRANSPORT.md`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/requirements.txt`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/tests/conftest.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/tests/test_full_parking_system.py`
- `modules/network/Parking_Network_Module_HTTP_TRANSPORT/Parking_Network_Module/app/adapters.py`
- `modules/network/Parking_Network_Module_HTTP_TRANSPORT/Parking_Network_Module/app/main.py`
- `modules/supervisor/Supervisor_Agent_Module/supervisor/adapter.py`
- `requirements-test.txt`
- `requirements.txt`
- `scripts/build_source_release.py`
- `scripts/launch_test_services.py`
- `scripts/run_all_tests.py`
- `scripts/start.ps1`
- `scripts/start_services.py`
- `scripts/verify_gemma_bridge.py`
- `scripts/verify_release.py`
- `tests/test_account_api.py`
- `tests/test_agency_onboarding.py`
- `tests/test_agency_staff.py`
- `tests/test_agent_runtime.py`
- `tests/test_browser_journey.py`
- `tests/test_conversation_memory.py`
- `tests/test_conversational_assistant.py`
- `tests/test_cross_module_e2e.py`
- `tests/test_launcher_security.py`
- `tests/test_master_workflows.py`
- `tests/test_portal_browser.py`
- `tests/test_supervisor_integration_hardening.py`
- `tests/test_support_api.py`
- `tests/test_support_browser.py`

### Removed from the release (26)

- `modules/access/Physical_Access_Control_Module/README.md.bak`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/vision/__init__.py`
- `modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/vision/anpr.py`
- `modules/pms/Parking_Management_System/.gitignore`
- `modules/pms/Parking_Management_System/README.md`
- `modules/pms/Parking_Management_System/app/__init__.py`
- `modules/pms/Parking_Management_System/app/adapters.py`
- `modules/pms/Parking_Management_System/app/config.py`
- `modules/pms/Parking_Management_System/app/database.py`
- `modules/pms/Parking_Management_System/app/main.py`
- `modules/pms/Parking_Management_System/app/models.py`
- `modules/pms/Parking_Management_System/app/schemas.py`
- `modules/pms/Parking_Management_System/app/security.py`
- `modules/pms/Parking_Management_System/app/services/__init__.py`
- `modules/pms/Parking_Management_System/app/services/parking_service.py`
- `modules/pms/Parking_Management_System/app/vision/__init__.py`
- `modules/pms/Parking_Management_System/app/vision/anpr.py`
- `modules/pms/Parking_Management_System/docs/API_GUIDE.md`
- `modules/pms/Parking_Management_System/docs/ARCHITECTURE.md`
- `modules/pms/Parking_Management_System/docs/IMPLEMENTATION_CHECKLIST.md`
- `modules/pms/Parking_Management_System/requirements.txt`
- `modules/pms/Parking_Management_System/scripts/seed_demo.py`
- `modules/pms/Parking_Management_System/tests/__init__.py`
- `modules/pms/Parking_Management_System/tests/conftest.py`
- `modules/pms/Parking_Management_System/tests/test_end_to_end.py`
- `modules/pms/Parking_Management_System/tests/test_full_parking_system.py`
