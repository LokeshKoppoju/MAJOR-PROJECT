import os
import hmac
from typing import Any
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .core import AgentCore, ALLOWED_CONTEXT_FIELDS, TOOLS

app = FastAPI(title="Smart Parking AI / Agent Layer", version="1.0.0")
core = AgentCore(
    confirmation_secret=os.getenv("AGENT_CONFIRMATION_SECRET"),
    state_db_path=os.getenv("AGENT_STATE_DB", "./agent_state.sqlite3"),
)

_REQUEST_ID_PATTERN = r"^[A-Za-z0-9._:-]{1,128}$"


class PlanReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000)
    context: dict[str, Any] = Field(default_factory=dict)
    request_id: str | None = Field(default=None, max_length=128, pattern=_REQUEST_ID_PATTERN)

    @field_validator("text")
    @classmethod
    def text_must_not_be_whitespace(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value

    @field_validator("context")
    @classmethod
    def validate_context(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 16:
            raise ValueError("context has too many fields")
        for key, item in value.items():
            if key not in ALLOWED_CONTEXT_FIELDS:
                raise ValueError(f"unsupported context field: {key}")
            if not isinstance(item, str):
                raise ValueError("context values must be strings")
            if len(item) > 512:
                raise ValueError("context value is too long")
        return value


class ExecuteReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)
    confirmation_receipt: str | None = Field(default=None, max_length=2048)
    idempotency_key: str | None = Field(default=None, max_length=128)

    @field_validator("arguments")
    @classmethod
    def argument_count_bounded(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 16:
            raise ValueError("too many tool arguments")
        return value


@app.get("/health")
def health():
    return {"status": "ok", "module": "ai-agent", "authority": "planning_only", "execution": "mock_only"}


@app.post("/api/v1/agent/plan")
def plan(req: PlanReq):
    return core.build_plan(req.text, req.context, req.request_id).__dict__


@app.post("/api/v1/agent/execute-mock", description="Mock-only tool execution. Requires X-Agent-Service-Token from the trusted backend and an action-bound HMAC receipt for writes.")
def execute(req: ExecuteReq, x_agent_service_token: str | None = Header(default=None)):
    # Internal tool execution is disabled unless a strong service token is configured.
    # The caller must be the trusted User Application backend, never an untrusted browser.
    expected_token = os.getenv("AGENT_SERVICE_TOKEN")
    if not expected_token or len(expected_token.encode("utf-8")) < 32:
        raise HTTPException(status_code=503, detail="Mock execution disabled: configure AGENT_SERVICE_TOKEN (32+ bytes).")
    if not x_agent_service_token or not hmac.compare_digest(x_agent_service_token, expected_token):
        raise HTTPException(status_code=401, detail="Invalid or missing agent service token.")
    # Deliberately no `user_confirmed` boolean: only a signed, scoped receipt can authorize a write.
    return core.execute_mock(
        {"tool": req.tool, "arguments": req.arguments},
        confirmation_receipt=req.confirmation_receipt,
        idempotency_key=req.idempotency_key,
    )


@app.get("/api/v1/agent/tools")
def tools():
    return [
        {"name": spec.name, "risk": spec.risk.value,
         "required_fields": list(spec.required_fields), "description": spec.description}
        for spec in TOOLS.values()
    ]
