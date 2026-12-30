# V26 verification entry point

See the [consolidated release guide](docs/PARKFLOW_V26_FINAL_CONSOLIDATION.md), [V26 test report](docs/FINAL_TEST_REPORT.md) and [Lara reliability review](docs/V26_LARA_RELIABILITY.md).

The Lara reliability post-review checks on 30 December 2026 passed 53 focused location/handoff/reliability tests and three separately run multi-process integration tests. Python compilation and evaluation-script CLI validation also passed. The multi-process tests use a fixture model, not live Gemma. The live Gemma and full multi-service gateway evaluations still require the user's running model endpoint and local ParkFlow service stack.

A full root test run was not completed in one invocation; targeted and isolated suites, plus service-dependent limitations, are recorded in the Lara reliability review.
