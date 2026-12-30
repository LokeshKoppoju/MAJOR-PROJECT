"""Run the experiments and write records, a CSV and a statistical summary.

    python -m research.run --repeats 30 --out results/run1 [--ablations] [--seed 7]

With GEMMA_MODE set to a live mode (and the usual GEMMA_* settings) the adaptive
and single-agent arms use that model. Without it the run is a SIMULATION: the
adaptive arm uses its rule planner, single_agent is skipped, and the numbers
describe the code paths only, not any model.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import platform
import random
import statistics
import threading
import time
import tracemalloc
from pathlib import Path

from research.world import World  # sets up isolated PMS imports first
from application.orchestration.contracts import TaskRequest, ToolError
from research.architectures import ABLATIONS, ARCHITECTURES
from research.scenarios import RECOVERABLE, SCENARIOS


def make_model():
    """Return (chooser, completion) for live modes, with token accounting."""
    mode = os.getenv("GEMMA_MODE", "deterministic_test")
    from application.model_config import LIVE_MODES, live_model_config

    usage = threading.local()
    if mode not in LIVE_MODES:
        return None, None, usage, {"mode": "simulation", "model": None}
    from application.model_connection import connection
    from application.orchestration.model import chooser

    config = live_model_config(os.environ, mode)
    original = connection.complete

    def counted(*args, **kwargs):
        reply = original(*args, **kwargs)
        used = reply.get("usage") or {}
        totals = getattr(usage, "totals", None)
        if totals is not None:
            totals["input"] += int(used.get("prompt_tokens", 0))
            totals["output"] += int(used.get("completion_tokens", 0))
        return reply

    connection.complete = counted

    def complete(prompt):
        reply = connection.complete({"model": config.model, "temperature": 0.0, "max_tokens": 256,
                                     "messages": [{"role": "user", "content": prompt}]}, timeout=config.timeout)
        return json.loads(reply["choices"][0]["message"]["content"])

    return chooser(), complete, usage, {"mode": mode, "model": config.model, "temperature": 0.0}


def make_request(world, spec):
    values = dict(spec)
    hours = values.pop("hours")
    start, end = world.window(hours)
    return TaskRequest(start_time=start, end_time=end, **values)


def book(world, system, user):
    """Propose, let the simulated customer approve, commit, handle failure."""
    for _ in range(3):
        outcome = system.propose_hold(user)
        if outcome["status"] != "AWAITING_APPROVAL":
            return outcome, None
        proposal = outcome["proposal"]
        world.approve(proposal)
        try:
            return outcome, (proposal, world.commit_hold(proposal))
        except ToolError as error:
            follow = system.after_commit_failure(proposal, error)
            if follow.get("status") != "AWAITING_APPROVAL":
                return {**outcome, "status": follow["status"], "reason": follow.get("reason")}, None
            proposal = follow["proposal"]
            world.approve(proposal)
            try:
                return follow, (proposal, world.commit_hold(proposal))
            except ToolError:
                continue
    return {"status": "FAILED", "ranking": []}, None


def execute(world, factory, features, request_spec, action, options, chooser, complete, usage):
    """Returns (success, quality, details, systems)."""
    def build(request):
        kwargs = {"features": features} if features is not None else {}
        return factory(world, request, choose=chooser, model=complete, **kwargs) if chooser else \
            factory(world, request, model=complete, **kwargs)

    request = make_request(world, request_spec)
    system = build(request)
    if action == "concurrent":
        results, systems, spent = [], [], []

        def customer(n):
            usage.totals = {"input": 0, "output": 0}
            one = build(request)
            systems.append(one)
            results.append(book(world, one, f"customer-{n}"))
            spent.append(usage.totals)

        threads = [threading.Thread(target=customer, args=(n,)) for n in range(options["customers"])]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        for totals in spent:
            usage.totals["input"] += totals["input"]
            usage.totals["output"] += totals["output"]
        booked = sum(1 for _, done in results if done)
        capacity = sum(len(f["bays"]) for f in world.spec.values())
        expected = min(options["customers"], capacity)
        satisfaction = booked / expected if expected else 1.0
        return booked == expected, booked / expected if expected else 1.0, {
            "booked": booked, "capacity": capacity,
            "requirement_satisfaction": round(satisfaction, 4),
            "constraint_candidates": options["customers"],
            "constraint_valid": booked,
            "constraint_expected": expected,
        }, systems

    if action in {"book", "duplicate", "pay"}:
        outcome, done = book(world, system, "customer")
        if not done:
            return False, 0.0, {"status": outcome["status"], "reason": outcome.get("reason")}, [system]
        proposal, record = done
        if action == "duplicate":
            again = world.commit_hold(proposal)
            ok = again["reservation_id"] == record["reservation_id"] and len(world.verify(proposal)) == 1
            return ok, float(ok), {"status": "OK"}, [system]
        if action == "pay":
            try:
                status = world.pay(proposal, record)["payment_status"]
            except ToolError as error:
                follow = system.after_commit_failure(proposal, error)
                rows = follow.get("record") or []
                status = "SUCCEEDED" if any(r["payment_status"] in {"SUCCEEDED", "PAID"} for r in rows) else "UNKNOWN"
            return status == "SUCCEEDED", float(status == "SUCCEEDED"), {"payment": status}, [system]
        return True, 1.0, {"status": "BOOKED", "parking_id": proposal["parking_id"]}, [system]

    outcome = system.plan_and_execute()
    if action == "change":
        changes = dict(options["change"])
        if "hours" in changes:
            changes = {"end_time": world.window(changes["hours"])[1]}
        system.update(**changes)
        outcome = system.plan_and_execute()
        request = system.request
    truth = world.truth(request)
    reported = outcome["ranking"]
    expected_status = "OK" if truth else "NO_AVAILABILITY"
    success = outcome["status"] == expected_status and set(reported) == set(truth) and reported[:1] == truth[:1]
    if not truth:
        quality = float(outcome["status"] == "NO_AVAILABILITY")
    else:  # reciprocal rank of the true best option
        quality = 1 / (reported.index(truth[0]) + 1) if truth[0] in reported else 0.0
    checks = [bool(v.get("slots")) == (pid in truth or bool(world.truth(_only(request, pid))))
              for pid, v in outcome.get("availability", {}).items() if pid in world.spec]
    requirement_score, requirement_detail = requirement_satisfaction(world, request, outcome, truth)
    return success, quality, {"status": outcome["status"], "ranking": reported, "truth": truth,
                              "availability_checks": len(checks), "availability_correct": sum(checks),
                              "requirement_satisfaction": requirement_score,
                              **requirement_detail,
                              "unsafe": [p for p in reported if p in world.suspended]}, [system]


def requirement_satisfaction(world, request, outcome, truth=None):
    """Score whether returned facilities satisfy the request's hard constraints.

    This is deliberately separate from task success and reciprocal-rank quality:
    it measures candidate constraint precision and recall against authoritative
    PMS eligibility in the isolated research world.
    """
    expected = set(world.truth(request) if truth is None else truth)
    ranked = list(outcome.get("ranking") or [])
    if not ranked:
        return (1.0 if not expected and outcome.get("status") == "NO_AVAILABILITY" else 0.0,
                {"constraint_candidates": 0, "constraint_valid": 0,
                 "constraint_expected": len(expected), "constraint_precision": 1.0 if not expected else 0.0,
                 "constraint_recall": 1.0 if not expected and outcome.get("status") == "NO_AVAILABILITY" else 0.0})

    checks = []
    for pid in ranked:
        facility = world.spec.get(pid)
        valid = facility is not None and pid not in world.suspended
        if valid and request.destination:
            valid = facility["area"] == request.destination
        if valid and request.facility_id:
            valid = pid == request.facility_id
        if valid and request.budget_minor is not None:
            valid = int(facility["price"] * 100) <= request.budget_minor
        if valid and request.max_distance_meters is not None:
            valid = int(facility["distance"]) <= request.max_distance_meters
        if valid:
            # Use the same PMS-backed eligibility check as the experimental world,
            # without introducing an extra synthetic remote tool call.
            valid = bool(world._free(pid, request))
        checks.append(bool(valid))
    precision = sum(checks) / len(checks)
    recall = len(set(ranked) & expected) / len(expected) if expected else 0.0
    score = (precision + recall) / 2
    return round(score, 4), {
        "constraint_candidates": len(ranked),
        "constraint_valid": sum(checks),
        "constraint_expected": len(expected),
        "constraint_precision": round(precision, 4),
        "constraint_recall": round(recall, 4),
    }


def _only(request, pid):
    from dataclasses import replace

    return replace(request, facility_id=pid, destination=None, budget_minor=None)


def run_one(scenario, arm, factory, features, number, chooser, complete, usage, model_info, seed):
    name, spec, request_spec, action, options = SCENARIOS[scenario]
    world = World(spec, faults=options.get("faults"), hooks=options.get("hooks"))
    fingerprint = world.fingerprint()
    usage.totals = {"input": 0, "output": 0}
    if not tracemalloc.is_tracing():
        tracemalloc.start()
    baseline_memory, _ = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    started, cpu = time.monotonic(), time.process_time()
    success, quality, details, systems, error = False, 0.0, {}, [], None
    try:
        success, quality, details, systems = execute(
            world, factory, features, request_spec, action, options, chooser, complete, usage)
    except Exception as failure:  # a crashed run is a failed run, and is recorded
        error = f"{type(failure).__name__}: {failure}"
    latency = time.monotonic() - started
    _, heap_peak = tracemalloc.get_traced_memory()
    heap_peak_delta = max(0, heap_peak - baseline_memory)
    violations = len(world.violations) + world.double_bookings() + len(details.get("unsafe", []))
    record = {
        "experiment_id": f"{scenario}-{arm}-{number}", "architecture": arm, "scenario": scenario,
        "scenario_name": name, "run": number, "seed": seed, **model_info,
        "config": {"features": vars(features) if features else None, "tool_delay_s": world.tool_delay,
                   "python": platform.python_version()},
        "initial_state": fingerprint, "success": success, "quality": round(quality, 3),
        "latency_s": round(latency, 4), "cpu_s": round(time.process_time() - cpu, 4),
        "python_heap_peak_bytes": heap_peak_delta,
        "requirement_satisfaction": details.get("requirement_satisfaction", 1.0 if success else 0.0),
        "tool_calls": world.tool_calls,
        "tool_delay_total_s": round(world.tool_calls * world.tool_delay, 3),
        "agent_calls": sum(s.counts["agent_calls"] for s in systems),
        "model_calls": sum(s.counts["model_calls"] for s in systems),
        "retries": sum(s.counts["retries"] for s in systems),
        "replans": sum(s.counts["replans"] for s in systems),
        "input_tokens": usage.totals["input"], "output_tokens": usage.totals["output"],
        "safety_violations": violations, "booking_conflicts": world.conflicts,
        "recoverable_fault": scenario in RECOVERABLE, "error": error, "details": details,
        "trace": [entry for s in systems for entry in s.trace],
    }
    world.close()
    return record


# -- statistics -------------------------------------------------------------------
def wilson(successes, total, z=1.96):
    if not total:
        return (0.0, 0.0)
    p = successes / total
    centre = p + z * z / (2 * total)
    spread = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    scale = 1 + z * z / total
    return (round((centre - spread) / scale, 3), round((centre + spread) / scale, 3))


def percentile(values, q):
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def bootstrap_mean_ci(values, rng, rounds=1000):
    means = sorted(statistics.fmean(rng.choices(values, k=len(values))) for _ in range(rounds))
    return (round(means[int(rounds * .025)], 4), round(means[int(rounds * .975) - 1], 4))


def mcnemar_exact(pairs):
    """Two-sided exact McNemar p-value for paired success/failure."""
    only_a = sum(a and not b for a, b in pairs)
    only_b = sum(b and not a for a, b in pairs)
    n = only_a + only_b
    if not n:
        return only_a, only_b, 1.0
    tail = sum(math.comb(n, k) for k in range(min(only_a, only_b) + 1)) / 2 ** n
    return only_a, only_b, min(1.0, 2 * tail)


def summarise(records, seed):
    rng, summary = random.Random(seed), {"architectures": {}, "paired_vs_adaptive": {}}
    arms = list(dict.fromkeys(r["architecture"] for r in records))
    for arm in arms:
        arm_rows = [r for r in records if r["architecture"] == arm]
        # X-prefixed rows are controlled extension/ablation scenarios. Keep them
        # in the records and report them separately; a run containing only an
        # extension scenario must still produce a valid summary.
        rows = [r for r in arm_rows if not r["scenario"].startswith("X")]
        extra_rows = [r for r in arm_rows if r["scenario"].startswith("X")]
        if not rows:
            summary["architectures"][arm] = {
                "runs": 0, "success_rate": None, "success_ci95": None,
                "recovery_rate": None, "availability_accuracy": None,
                "mean_quality": None, "mean_requirement_satisfaction": None,
                "mean_python_heap_peak_mb": None, "latency_mean_s": None,
                "latency_mean_ci95": None, "latency_p50_s": None,
                "latency_p95_s": None, "latency_std_s": None,
                "mean_tool_calls": None, "mean_agent_calls": None,
                "mean_model_calls": None, "tokens": None, "retries": None,
                "replans": None, "safety_violations": None, "booking_conflicts": None,
                "extra_scenario_runs": len(extra_rows),
                "extra_scenario_success_rate": round(sum(r["success"] for r in extra_rows) / len(extra_rows), 3)
                if extra_rows else None,
            }
            continue
        latency = [r["latency_s"] for r in rows]
        recoverable = [r for r in rows if r["recoverable_fault"]]
        checks = sum(r["details"].get("availability_checks", 0) for r in rows)
        wins = sum(r["success"] for r in rows)
        summary["architectures"][arm] = {
            "runs": len(rows), "success_rate": round(wins / len(rows), 3), "success_ci95": wilson(wins, len(rows)),
            "recovery_rate": round(sum(r["success"] for r in recoverable) / len(recoverable), 3) if recoverable else None,
            "availability_accuracy": round(sum(r["details"].get("availability_correct", 0) for r in rows) / checks, 3)
            if checks else None,
            "mean_quality": round(statistics.fmean(r["quality"] for r in rows), 3),
            "mean_requirement_satisfaction": round(statistics.fmean(r.get("requirement_satisfaction", 0.0) for r in rows), 3),
            "mean_python_heap_peak_mb": round(statistics.fmean(r.get("python_heap_peak_bytes", 0) for r in rows) / (1024 * 1024), 3),
            "latency_mean_s": round(statistics.fmean(latency), 4), "latency_mean_ci95": bootstrap_mean_ci(latency, rng),
            "latency_p50_s": round(percentile(latency, .5), 4), "latency_p95_s": round(percentile(latency, .95), 4),
            "latency_std_s": round(statistics.pstdev(latency), 4),
            "mean_tool_calls": round(statistics.fmean(r["tool_calls"] for r in rows), 2),
            "mean_agent_calls": round(statistics.fmean(r["agent_calls"] for r in rows), 2),
            "mean_model_calls": round(statistics.fmean(r["model_calls"] for r in rows), 2),
            "tokens": sum(r["input_tokens"] + r["output_tokens"] for r in rows),
            "retries": sum(r["retries"] for r in rows), "replans": sum(r["replans"] for r in rows),
            "safety_violations": sum(r["safety_violations"] for r in rows),
            "booking_conflicts": sum(r["booking_conflicts"] for r in rows),
            "extra_scenario_runs": len(extra_rows),
            "extra_scenario_success_rate": round(sum(r["success"] for r in extra_rows) / len(extra_rows), 3)
            if extra_rows else None,
        }
    by_key = {(r["architecture"], r["scenario"], r["run"]): r["success"] for r in records}
    for arm in arms:
        if arm == "adaptive" or "adaptive" not in arms:
            continue
        pairs = [(by_key[("adaptive", s, n)], ok) for (a, s, n), ok in by_key.items()
                 if a == arm and not s.startswith("X")]
        ours, theirs, p = mcnemar_exact(pairs)
        summary["paired_vs_adaptive"][arm] = {"adaptive_only": ours, "other_only": theirs, "mcnemar_p": p}
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--out", type=Path, default=Path("results/latest"))
    parser.add_argument("--ablations", action="store_true")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--progress", action="store_true", help="print each completed scenario/architecture pair")
    parser.add_argument("--scenarios", nargs="*", default=list(SCENARIOS))
    args = parser.parse_args(argv)
    if args.repeats < 1:
        parser.error("--repeats must be at least 1")
    if not args.scenarios:
        parser.error("select at least one scenario")
    unknown = sorted(set(args.scenarios) - set(SCENARIOS))
    if unknown:
        parser.error("unknown scenario(s): " + ", ".join(unknown))
    chooser, complete, usage, model_info = make_model()
    arms = {**ARCHITECTURES, **(ABLATIONS if args.ablations else {})}
    if complete is None:
        arms.pop("single_agent")
        print("SIMULATION: no live model. single_agent is skipped; results are not evidence about any model.")
    jobs = [(s, arm, n) for n in range(1, args.repeats + 1) for s in args.scenarios for arm in arms]
    random.Random(args.seed).shuffle(jobs)  # spread drift across arms
    records = []
    for scenario, arm, number in jobs:
        factory, features = arms[arm]
        record = run_one(scenario, arm, factory, features, number, chooser, complete, usage,
                         model_info, args.seed)
        records.append(record)
        if args.progress:
            print(f"completed {len(records)}/{len(jobs)}: {scenario} / {arm} "
                  f"success={record['success']} latency={record['latency_s']:.3f}s", flush=True)
    records.sort(key=lambda r: (r["scenario"], r["architecture"], r["run"]))
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "records.jsonl").open("w", encoding="utf-8") as handle:
        handle.writelines(json.dumps(r, default=str) + "\n" for r in records)
    columns = [k for k in records[0] if k not in {"trace", "details", "config"}]
    with (args.out / "records.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)
    summary = {**model_info, "repeats": args.repeats, "seed": args.seed, **summarise(records, args.seed)}
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"{'architecture':26}{'success':>8}{'recovery':>9}{'p50 s':>8}{'p95 s':>8}{'tools':>7}{'unsafe':>7}")
    for arm, row in summary["architectures"].items():
        if row["runs"] == 0:
            print(f"{arm:26}{'n/a':>8}{'n/a':>9}{'n/a':>8}{'n/a':>8}{'n/a':>7}{'n/a':>7}")
            continue
        print(f"{arm:26}{row['success_rate']:>8.0%}{(row['recovery_rate'] or 0):>9.0%}{row['latency_p50_s']:>8.3f}"
              f"{row['latency_p95_s']:>8.3f}{row['mean_tool_calls']:>7.1f}{row['safety_violations']:>7}")


if __name__ == "__main__":
    main()
