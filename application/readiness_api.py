"""Operator-only bounded readiness probes for trusted local ParkFlow services."""
import asyncio
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
import httpx
from starlette.concurrency import run_in_threadpool

router = APIRouter()


def core():
    from . import main
    return main


async def _probe(client, base, field, expected):
    if not base:
        return False
    try:
        async with client.stream('GET', base.rstrip('/') + '/health') as response:
            if response.status_code != 200:
                return False
            payload = bytearray()
            async for chunk in response.aiter_bytes():
                if len(payload) + len(chunk) > 8192:
                    return False
                payload.extend(chunk)
        body = json.loads(payload)
        return isinstance(body, dict) and body.get('status') == 'ok' and body.get(field) == expected
    except (httpx.HTTPError, ValueError):
        return False


async def _bounded_probe(client, base, field, expected):
    try:
        return await asyncio.wait_for(_probe(client, base, field, expected), timeout=1.5)
    except asyncio.TimeoutError:
        return False


async def collect_readiness(m):
    # PMS routes were validated at startup. The other two dependencies are fixed
    # loopback links identical to the gateway's supported transport targets.
    network = m.services.NETWORK
    if network not in {'http://127.0.0.1:8010', 'http://localhost:8010'}:
        network = None
    targets = [
        ('network', network, 'service', 'parking-network'),
        ('physical_access', 'http://127.0.0.1:8003', 'module', 'physical-access-control'),
        *((f'pms:{pid}', base, 'service', 'parking-management') for pid, base in sorted(m.PMS_ROUTES.items())),
    ]
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=.6,
                                 limits=httpx.Limits(max_connections=8)) as client:
        states = await asyncio.gather(*(_bounded_probe(client, *target[1:]) for target in targets))
    return {target[0]: 'ready' if good else 'unavailable' for target, good in zip(targets, states)}


@router.get('/api/admin/readiness')
async def readiness(req: Request):
    m = core()
    # Never contact any internal dependency for unauthorized requests.
    await run_in_threadpool(m.identity, req, 'operator')
    checks = await collect_readiness(m)
    ready = bool(checks) and all(value == 'ready' for value in checks.values())
    return JSONResponse({'ready': ready, 'scope': 'software dependencies',
                         'checks': checks, 'gemma_required_for_core_parking': False},
                        status_code=200 if ready else 503, headers={'Cache-Control': 'no-store'})
