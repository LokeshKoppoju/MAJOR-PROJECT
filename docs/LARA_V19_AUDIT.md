# ParkFlow conversation audit and V19 release

## Scope and evidence

The audit inventoried the application, specialist modules, deployment, notebooks, tooling and tests. Syntax checks parsed all 188 Python files present at the start of the final test run and checked the 10 JavaScript files with Node. Manual analysis traced the reported turn across browser, voice transport, gateway, state manager, planners, specialist dispatch, Network and PMS. This is a targeted behavioral audit with repository-wide syntax coverage. Each project feature was not individually certified.

The customer's transcript proves that the running app repeatedly requested a vehicle and later found availability. Neither the transcript nor the screenshot identifies the exact Gemma rewrite, model outcome or audio provider for each turn. The following reproducible code paths explain how that behavior is possible.

| Issue | Code-level cause | Change |
| --- | --- | --- |
| Vehicle detail disappears | The conversation planner can replace the text used for parsing with a shorter generated search string. The raw utterance was only displayed in the transcript. | Route supported explicit searches and vehicle replies through the server parser. When the model does normalize a search, apply explicit facts from the original utterance too. |
| The same question can repeat | The downstream Supervisor could answer with its own clarification even after the server parsed a complete trip. A question rewriter could also change the wording. | Use the validated trip for read-only discovery through the existing Supervisor and tool contracts. In this path the question comes from the actual missing field. A rejected model proposal on a complete search no longer replays a redundant question. |
| The follow-up loses the request to prepare a hold | The model's one-turn prepare-hold flag did not persist across clarifications. The standard flow stopped at a recommendation. | Persist a typed search goal for supported explicit closest, estimate and hold-preview requests. Resume it on a recognized follow-up supplying missing trip details. |
| First suggested result may differ from closest option | The normal recommendation score balances distance, price, availability and other factors. | For an explicit closest request, check eligible results in increasing distance order. Try up to five candidate facilities and use PMS availability and the actual slot estimate. |
| Results might imply success too early | Discovery summaries and availability cards show matches, while booking depends on vehicle registration and a current PMS quote. | Generate a signed preview through the existing Safety Layer and executor. A matching registered car is needed. If the user has several, Lara asks which one to use. The preview creates no reservation. |
| Docker can look healthy while the app cannot log in | The Compose health check uses pg_isready, which reports the server status independently of whether the supplied credentials are valid. | Run an authenticated SELECT 1 over the same TCP connection configuration before launching the app. Report a profile mismatch without exposing credentials or changing the Docker volume. |

An address or area alias may represent a demo facility coordinate. If you ask about Hitech City and see zero distance, that is distance from the chosen search coordinate. It is not walking distance or a reading of your location.

## Implementation order

1. Preserve authoritative facts and make the missing-field question come from saved state.
2. Carry the search goal across clarification turns. Reuse the existing typed Supervisor, permissions, availability tools and approval workflow.
3. Sort by explicit distance preference and fetch a current PMS estimate. Prepare a preview only when requested.
4. Fail early on a PostgreSQL profile mismatch. Keep the previous database and configuration in place.
5. Run focused regressions, browser and service integration tests, and validate a source-only release.

## Changed source

- `application/lara.py` partitions explicit searches from model-led turns, carries the search goal through selection, and returns a verified quote or hold preview.
- `application/conversation_manager.py` persists the typed search goal, keeps facts supplied in the original utterance, and uses a validated read plan for complete explicit searches.
- `application/main.py` routes typed combined requests through the same Lara controller used by live transcripts.
- `scripts/agent_setup.py` and `scripts/start.ps1` validate the authenticated PostgreSQL connection during startup.
- `tests/test_lara_context.py` covers the exact Hitech City utterance in the parser, a full one-turn request against the local two-facility backend, a single clarification continuation, and explicit refusal to prepare a hold. The backend tests assert the ledger is empty before confirm.
- `tests/test_agent_startup_check.py` verifies that PostgreSQL authentication failures get a concise diagnostic without exposing the underlying error text.
- `MANIFEST.json` is generated in the package with hashes of the delivered files.

## Verification and limits

The final selected suite ran against the local gateway, Network, two PMS instances and PAC. **99 passed and 1 skipped.** The separate startup diagnostics regression passed. Tested browser cases used Chromium. The skipped case needs the optional ElevenLabs SDK. The Hitech phrase was tested with demo aliases enabled, and the end-to-end combined request used Central Metro in the two-facility integration fixture. No live Gemma or ElevenLabs accounts were used in this release verification.

The package is ready for a local Windows trial. Production readiness, live Kaggle and ElevenLabs latency and the complete twelve-facility voice journey remain to be verified. There is no acoustic or model-quality certification here. Estimates are PMS parking estimates and do not guarantee a separate charging tariff. Search selects the first viable verified option from a bounded shortlist, with no guarantee about unverified or unlisted facilities. Keep the existing .env and runtime_data, including agents.env. See LARA_LIVE_VOICE.md for live voice setup. An existing pending preview can be discarded before testing a fresh request.

## External references

- [Pydantic models and validation](https://docs.pydantic.dev/latest/concepts/models/)
- [PostgreSQL pg_isready behavior](https://www.postgresql.org/docs/current/app-pg-isready.html)
