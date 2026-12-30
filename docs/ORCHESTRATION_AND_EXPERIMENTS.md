# Adaptive orchestration and experiments

## Supervisor (`application/orchestration/`)

After each step the Supervisor derives what is still missing from the request and
the evidence held. It is not a stored sequence.

* Skips location and discovery when the facility is already known.
* Checks availability in parallel.
* Validates that evidence names the right facility, comes from the PMS and is fresh.
* Retries a transient read once, and only that step.
* Excludes a failed facility and reports it; widens the search once if nothing fits.
* A changed requirement discards only the results it makes stale.
* A customer-approved write is never repeated. An uncertain result is verified; a
  conflict produces a new proposal that needs new approval.
* Limits: tool calls, model calls, attempts, step time, total time, parallelism.

Specialists (location, discovery, availability, recommendation, booking) are
deterministic executors. **The model only chooses between legal recovery options.**
With no fault, the adaptive arm makes no model calls. Describe the contribution
that way: constrained adaptive control, with limited model involvement.

### Where it runs

* Experiments: all of the above.
* Gateway: discovery only, when `PARKFLOW_ORCHESTRATOR=adaptive` and
  `AGENT_PLATFORM_ENABLED=false`. Budget and price preference are not yet passed
  from Lara. Booking still uses the gateway's preview and approval.
* The distributed worker platform is separate (`AGENT_ORCHESTRATION=fixed|dynamic`)
  and is not one of the experiment arms.

## Running experiments

    pip install -r requirements.txt
    python -m research.run --repeats 30 --ablations --out results/run1

For live runs set `GEMMA_MODE` and the usual `GEMMA_*` variables. Outputs:
`records.jsonl` (with traces), `records.csv`, `summary.json`.

Arms: `fixed`, `fixed_retry` (control: same single retry), `single_agent` (live
model only), `adaptive`, and four ablations. Scenarios S01-S15 follow the brief.
X01 (corrupted evidence) is extra, excluded from the headline summary, and is the
only scenario where the no-validation ablation differs.

## What the framework is, and is not

* It runs the real PMS availability, hold, pricing, locking and sandbox payment
  functions on throwaway databases.
* HTTP transport, the Network directory, governance and the cross-facility rule
  are simulated in `research/world.py`.
* Latency is dominated by an injected 20 ms per tool call. Use it to compare call
  structure, not as production latency.
* Resource use is CPU time only. Token counts exist only for live runs.

## Before citing results

1. Run with the live model. A simulation says nothing about a model.
2. Have someone else write held-out scenarios. These scenarios and the recovery
   rules have the same author, so adaptive success is expected by construction.
3. Compare against `fixed_retry`, not only `fixed`.
4. Repeats of deterministic runs are not independent samples; do not read the
   McNemar p-value from a simulation as significance.
