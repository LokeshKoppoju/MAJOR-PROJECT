from __future__ import annotations

import os
import hmac
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .adapter import DeterministicMockAdapter, LlamaCppHTTPAdapter
from .core import SupervisorCore
from .models import SlotValues


def _build_core() -> SupervisorCore:
    backend = os.getenv("SUPERVISOR_BACKEND", "mock").casefold()
    if backend == "mock":
        return SupervisorCore(DeterministicMockAdapter())
    if backend in {"llama_cpp", "llamacpp"}:
        allow_remote = os.getenv("LLAMA_CPP_ALLOW_REMOTE", "0") == "1"
        adapter = LlamaCppHTTPAdapter(
            base_url=os.getenv("LLAMA_CPP_BASE_URL", "http://127.0.0.1:8080/v1"),
            model=os.getenv("LLAMA_CPP_MODEL", "local-model"),
            api_key=os.getenv("LLAMA_CPP_API_KEY"),
            timeout_seconds=float(os.getenv("LLAMA_CPP_TIMEOUT_SECONDS", "45")),
            allow_remote=allow_remote,
        )
        return SupervisorCore(adapter)
    raise RuntimeError("SUPERVISOR_BACKEND must be 'mock' or 'llama_cpp'.")


core = _build_core()
app = FastAPI(title="Smart Parking Supervisor Agent", version="0.1.0", description="Planning/proposal API only. Does not execute tools or authorize parking/gates.")


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(strict=True, min_length=1, max_length=2000)
    context: dict = Field(default_factory=dict)
    request_id: str | None = Field(default=None, strict=True, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]{1,128}$")

    @field_validator("message")
    @classmethod
    def message_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message must not be blank")
        return value

    @field_validator("context")
    @classmethod
    def context_must_be_allowlisted(cls, value: dict) -> dict:
        if len(value) > 16:
            raise ValueError("context has too many fields")
        # Full type/field validation also happens in SupervisorCore.
        SlotValues.model_validate(value)
        return value


def _check_internal_token(supplied: str | None) -> None:
    expected = os.getenv("SUPERVISOR_SERVICE_TOKEN")
    # Loopback-only development can operate without a token. A configured token is always enforced.
    if expected:
        if len(expected.encode("utf-8")) < 32 or not supplied or not hmac.compare_digest(supplied, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing Supervisor service token.")


@app.get("/health")
def health():
    return {"status": "ok", "module": "supervisor", "mode": core.adapter.name, "execution": "disabled"}


@app.post("/api/v1/supervisor/plan")
def create_plan(req: PlanRequest, x_supervisor_service_token: str | None = Header(default=None)):
    _check_internal_token(x_supervisor_service_token)
    result = core.plan(req.message, req.context, req.request_id)
    return result.to_public_dict()
