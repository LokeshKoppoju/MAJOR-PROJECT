> **Historical phase snapshot.** This file predates the V26 consolidation. Current implementation and remaining gates are documented in [V26 Final Consolidation](PARKFLOW_V26_FINAL_CONSOLIDATION.md).

# Phases 3 to 6: what is and is not done

## Phase 3: orchestration (mechanics done, live model unverified)

`AGENT_ORCHESTRATION=dynamic` (default is `fixed`) with `AGENT_PLATFORM_ENABLED=true`:
the Supervisor verifies availability in batches, retries a failed facility once,
may stop early once three options are verified, skips ranking when there is
nothing to rank, falls back to the deterministic order if ranking fails, and
reports facilities it could not check. Guards are in
`application/agent_platform/planning.py`; no step can write.

This is bounded planning over a small action set, for discovery only. The model
chooses only when more than one step is legal. It is not general autonomy, and
booking, payment, operations and support are still single delegated steps.

## Phase 4: Lara and Gemma (not done)

Only the location-parsing and facility-memory fixes from the earlier failures.
Live Gemma, ElevenLabs, streaming and interruption were not verified or changed.

## Phase 5: applications (partly done)

Publication submit and review screens, and agency business-profile editing.
No redesign of the apps or the 3D view.

## Phase 6: evaluation (harness only)

`python -m scripts.evaluate_orchestration --repeats 10 --out results.json`
compares the fixed workflow, dynamic orchestration and a single-model approach.
It reports success, accuracy, latency, model calls, tokens, tool calls, retries
and unsafe results. Run with your GEMMA_* settings for real measurements.

A simulation run checked the harness only. In it, the approaches differed in the
injected-fault scenarios because dynamic orchestration retries. A fixed pipeline
given the same retry would likely close that gap, so include that control before
attributing any benefit to multiple agents. Single-model latency is not
comparable in simulation, since it makes no calls and uses no queue.

## Tests (Linux, deterministic and fixture models)

PMS 57, Network 75, Safety 98, Supervisor 69, Physical access 43, root and
browser 258: 600 passed, 0 failed, 2 skipped.
The launcher was last exercised end to end after Phase 2.
