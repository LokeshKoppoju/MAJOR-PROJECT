"""Birth-death queues. Rates are per hour, durations in minutes."""

from math import exp, log, isfinite, fsum
from statistics import fmean, pstdev


def estimate(arrivals, service, servers=1, capacity=None, process="entry_gate"):
    if process not in {"entry_gate", "parking_space", "exit_gate"}:
        raise ValueError("Specify the process being modelled")
    if (
        not all(
            type(x) in (int, float) and isfinite(x) and 0 <= x <= 1e7
            for x in (arrivals, service)
        )
        or service < 1e-5
    ):
        raise ValueError("Invalid hourly rates")
    if (
        type(servers) != int
        or not 1 <= servers <= 10000
        or (
            capacity is not None
            and (type(capacity) != int or not servers <= capacity <= 20000)
        )
    ):
        raise ValueError("Invalid server count or total system capacity")
    load = arrivals / service
    rho = load / servers
    result = dict(
        process=process,
        kind="analytical",
        servers=servers,
        capacity=capacity,
        arrival_per_hour=arrivals,
        service_per_server_hour=service,
        offered_load_ratio=rho,
        model=f"M/M/{servers}" + ("" if capacity is None else f"/{capacity}"),
    )
    if capacity is None and rho >= 1:
        return dict(
            result,
            status="OVERLOADED",
            wait_minutes=None,
            total_minutes=None,
            utilization=None,
            queue_length=None,
            system_length=None,
        )
    if arrivals == 0:
        return dict(
            result,
            status="IDLE",
            wait_minutes=0,
            total_minutes=60 / service,
            utilization=0,
            p_empty=1,
            p_wait=0,
            p_block=0,
            queue_length=0,
            system_length=0,
            effective_per_hour=0,
        )
    # Log weights avoid factorial overflow. The infinite tail starts at c.
    last = capacity or servers
    weights = [0.0]
    for n in range(1, last + 1):
        weights.append(weights[-1] + log(load) - log(min(n, servers)))
    top = max(weights)
    mass = [exp(w - top) for w in weights]
    if capacity is None:
        mass[-1] /= 1 - rho
    z = fsum(mass)
    block = mass[-1] / z if capacity else 0
    rate = arrivals * (fsum(mass[:-1]) / z if capacity else 1)
    if capacity:
        delay = fsum(mass[servers:-1]) / fsum(mass[:-1])
        line = fsum((n - servers) * mass[n] for n in range(servers, last + 1)) / z
    else:
        delay = mass[-1] / z
        line = delay * rho / (1 - rho)
    wait = line / rate
    return dict(
        result,
        status="FINITE" if capacity else "STABLE",
        p_empty=mass[0] / z,
        p_wait=delay,
        p_block=block,
        utilization=rate / service / servers,
        effective_per_hour=rate,
        queue_length=line,
        system_length=line + rate / service,
        wait_minutes=60 * wait,
        total_minutes=60 * (wait + 1 / service),
    )


def from_events(times, service_seconds, window_seconds, servers, process):
    """One explicit observation window and independently observed service durations."""
    if (
        not isfinite(window_seconds)
        or window_seconds <= 0
        or len(times) < 3
        or len(service_seconds) < 2
    ):
        raise ValueError("Insufficient observations")
    ordered = sorted(times)
    if any(not isfinite(x) or x < 0 or x >= window_seconds for x in ordered) or any(
        not isfinite(x) or x <= 0 for x in service_seconds
    ):
        raise ValueError("Invalid observation")
    gaps = [b - a for a, b in zip(ordered, ordered[1:])]
    out = estimate(
        len(times) * 3600 / window_seconds,
        3600 / fmean(service_seconds),
        servers,
        process=process,
    )
    out.update(
        service_cv=pstdev(service_seconds) / fmean(service_seconds),
        gap_cv=pstdev(gaps) / fmean(gaps) if fmean(gaps) > 0 else None,
    )
    return out
