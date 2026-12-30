"""Summaries computed only from recorded runs. Failed runs are never dropped."""
import math
import random
import statistics


def wilson(successes, n, z=1.96):
    if not n:
        return None
    p, d = successes / n, 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(100 * max(0, centre - half), 1), round(100 * min(1, centre + half), 1)]


def percentile(values, q):
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _mean(items, key):
    values = [float(r[key]) for r in items if r.get(key) is not None]
    return round(statistics.fmean(values), 4) if values else None


def _weighted_mean(items, value_key, weight_key):
    weighted = total = 0.0
    for row in items:
        value = row.get(value_key)
        weight = int(row.get(weight_key) or 0)
        if value is None or weight <= 0:
            continue
        weighted += float(value) * weight
        total += weight
    return weighted / total if total else None


def _mean_pct(items, key, weight_key):
    value = _weighted_mean(items, key, weight_key)
    return round(value * 100, 1) if value is not None else None


def summarise(rows):
    groups = {}
    for row in rows:
        groups.setdefault(row['architecture'], []).append(row)
    report = {}
    for name, items in sorted(groups.items()):
        latency = [r['latency_ms'] for r in items]
        passed = sum(r['success'] for r in items)
        faulted = [r for r in items if r['recoverable_fault']]
        report[name] = {
            'runs': len(items), 'success_rate_pct': round(100 * passed / len(items), 1),
            'success_ci95_pct': wilson(passed, len(items)),
            'recovery_rate_pct': round(100 * sum(r['success'] for r in faulted) / len(faulted), 1) if faulted else None,
            'latency_mean_ms': round(statistics.fmean(latency), 1), 'latency_p50_ms': round(percentile(latency, .5), 1),
            'latency_p95_ms': round(percentile(latency, .95), 1),
            'latency_sd_ms': round(statistics.stdev(latency), 1) if len(latency) > 1 else 0.0,
            **{f'mean_{k}': round(statistics.fmean(r[k] for r in items), 2)
               for k in ('tool_calls', 'model_calls', 'agent_calls', 'retries', 'input_tokens', 'output_tokens')},
            'blocked_unconsented_actions': sum(r['safety_violations'] for r in items),
            'booking_conflicts': sum(r['booking_conflicts'] for r in items),
            'availability_accuracy_pct': _mean_pct(items, 'availability_accuracy', 'availability_samples'),
            'availability_accuracy_samples': sum(int(r.get('availability_samples') or 0) for r in items),
            'recommendation_quality_mean': round(_weighted_mean(items, 'recommendation_quality', 'recommendation_samples'), 4)
                if _weighted_mean(items, 'recommendation_quality', 'recommendation_samples') is not None else None,
            'recommendation_quality_samples': sum(int(r.get('recommendation_samples') or 0) for r in items)}
    return report


def paired_difference(rows, a, b, key, iterations=4000, seed=7):
    """Bootstrap CI of mean(a - b) over matched (scenario, run) pairs."""
    index = {(r['architecture'], r['scenario'], r['run']): r[key] for r in rows}
    deltas = [float(index[(a, s, n)]) - float(index[(b, s, n)])
              for (arch, s, n) in index
              if arch == a and (b, s, n) in index
              and index[(a, s, n)] is not None and index[(b, s, n)] is not None]
    if len(deltas) < 2:
        return None
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(deltas, k=len(deltas))) for _ in range(iterations))
    return {'pairs': len(deltas), 'mean_difference': round(statistics.fmean(deltas), 3),
            'ci95': [round(percentile(means, .025), 3), round(percentile(means, .975), 3)]}
