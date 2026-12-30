"""Staging-only fixed-target HTTP boundary for the three browser applications."""
import os
import re

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from .health import EDGES

mode = os.environ["PARKFLOW_EDGE"]
port, upstream = EDGES[mode]
hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
allowed_headers = {"cookie", "content-type", "origin", "sec-fetch-site", "x-csrf-token",
                   "x-agency-request-token", "accept"}
response_headers = {"content-type", "cache-control", "content-security-policy",
                    "content-disposition", "x-content-type-options", "x-frame-options",
                    "referrer-policy", "retry-after"}
max_body = 256 * 1024
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)


def permitted(path: str) -> bool:
    if path in {"/", "/health"}:
        return True
    if path in {"/static/parkflow-theme.css", "/static/parkflow-garage.webp"}:
        return True
    if path in {"/parkflow-account.js", "/parkflow-support.js"}:
        return mode == "customer"
    if path == "/static/portals.css":
        return mode in {"agency", "admin"}
    if path == "/static/qr-decoder.js":
        return mode == "agency"
    if not re.fullmatch(r"/api/[A-Za-z0-9_/-]+", path) or "//" in path:
        return False
    if path in {"/api/login", "/api/logout", "/api/me", "/api/csrf"}:
        return True
    scope = path.split("/")[2]
    # Cookies, CSRF, roles and ownership are enforced again inside the apps.
    if mode == "agency":
        return scope == "agency"
    if mode == "admin":
        return scope in {"admin", "operator"}
    return scope not in {"admin", "agency", "operator"}


@app.api_route("/{tail:path}", methods=["GET", "HEAD", "POST", "PATCH", "DELETE", "PUT"])
async def forward(tail: str, request: Request):
    host_values = request.headers.getlist("host")
    if len(host_values) != 1 or host_values[0] not in hosts:
        raise HTTPException(400, "Use the configured loopback staging address")
    host = host_values[0]
    path = "/" + tail
    if not permitted(path):
        raise HTTPException(404, "Not Found")
    origin = request.headers.get("origin")
    if origin and origin != "http://" + host:
        raise HTTPException(403, "Staging origin mismatch")
    if request.headers.get("sec-fetch-site", "none") not in {"same-origin", "none"}:
        raise HTTPException(403, "Cross-site staging request denied")
    if path == "/health":
        try:
            async with httpx.AsyncClient(timeout=.5, trust_env=False) as client:
                target = await client.get(f"http://127.0.0.1:{upstream}/health")
                target.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(503, "App is not ready") from exc
        return Response(status_code=200, headers={"Cache-Control": "no-store"})
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > max_body:
            raise HTTPException(413, "Request too large")
        chunks.extend(chunk)
    headers = {k: v for k, v in request.headers.items() if k in allowed_headers}
    headers["host"] = host
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=30) as client:
            result = await client.request(request.method, f"http://127.0.0.1:{upstream}{path}",
                                          params=request.query_params, headers=headers, content=bytes(chunks))
    except httpx.HTTPError as exc:
        raise HTTPException(503, "App upstream unavailable") from exc
    # Canonical paths are required; do not relay internal absolute redirects.
    if 300 <= result.status_code < 400 and "location" in result.headers:
        raise HTTPException(404, "Use the canonical staging URL")
    response = Response(result.content, status_code=result.status_code,
                        headers={k: v for k, v in result.headers.items() if k in response_headers})
    for cookie in result.headers.get_list("set-cookie"):
        response.headers.append("set-cookie", cookie)
    if "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response
