"""Optional OpenTelemetry traces and metrics; application correctness never depends on telemetry."""
from __future__ import annotations

import contextlib
import logging
import os
import threading
import time

log = logging.getLogger(__name__)
_lock = threading.Lock()
_initialized = False
_tracer = None
_meter = None
_request_counter = None
_request_latency = None
_agent_counter = None
_tool_counter = None


def init_telemetry() -> bool:
    global _initialized, _tracer, _meter, _request_counter, _request_latency, _agent_counter, _tool_counter
    with _lock:
        if _initialized:
            return _tracer is not None
        _initialized = True
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
        try:
            from opentelemetry import trace, metrics
            if endpoint:
                from opentelemetry.sdk.resources import Resource
                from opentelemetry.sdk.trace import TracerProvider
                from opentelemetry.sdk.trace.export import BatchSpanProcessor
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
                resource = Resource.create({"service.name": os.getenv("OTEL_SERVICE_NAME", "parkflow-gateway"),
                                           "service.version": os.getenv("PARKFLOW_RELEASE", "v26")})
                provider = TracerProvider(resource=resource)
                provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
                trace.set_tracer_provider(provider)
                try:
                    from opentelemetry.sdk.metrics import MeterProvider
                    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
                    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
                    reader = PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=endpoint))
                    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[reader]))
                except ImportError:
                    log.warning("OpenTelemetry metrics SDK/exporter missing; traces remain enabled")
            _tracer = trace.get_tracer("parkflow.application")
            _meter = metrics.get_meter("parkflow.application")
            _request_counter = _meter.create_counter("parkflow.http.requests", description="Gateway HTTP requests")
            _request_latency = _meter.create_histogram("parkflow.http.duration", unit="ms", description="Gateway request duration")
            _agent_counter = _meter.create_counter("parkflow.agent.operations", description="Agent operations by role and outcome")
            _tool_counter = _meter.create_counter("parkflow.tool.calls", description="Authorised application tool calls")
            return True
        except ImportError:
            log.info("OpenTelemetry packages are not installed; correlation IDs and structured logs remain active")
            return False
        except Exception as exc:
            log.warning("OpenTelemetry initialization failed (%s); continuing without exporter", type(exc).__name__)
            _tracer = None
            return False


@contextlib.contextmanager
def span(name: str, attributes: dict | None = None):
    if _tracer is None:
        yield None
        return
    from opentelemetry.trace import Status, StatusCode
    from .observability import current_request_id
    attrs = dict(attributes or {})
    if current_request_id():
        attrs.setdefault("parkflow.request_id", current_request_id())
    with _tracer.start_as_current_span(name, attributes=attrs) as current:
        try:
            yield current
        except Exception as exc:
            current.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            current.record_exception(exc)
            raise


def inject_headers(headers: dict | None = None) -> dict:
    result = dict(headers or {})
    if _tracer is not None:
        try:
            from opentelemetry.propagate import inject
            inject(result)
        except Exception:
            pass
    return result


def record_http(method: str, path: str, status_code: int, duration_ms: float):
    attrs = {"http.request.method": method, "http.route": path[:120], "http.response.status_code": int(status_code)}
    if _request_counter:
        _request_counter.add(1, attrs)
    if _request_latency:
        _request_latency.record(max(0.0, float(duration_ms)), attrs)


def record_agent(role: str, outcome: str):
    if _agent_counter:
        _agent_counter.add(1, {"agent.role": role[:40], "agent.outcome": outcome[:40]})


def record_tool(tool: str, outcome: str):
    if _tool_counter:
        _tool_counter.add(1, {"tool.name": tool[:60], "tool.outcome": outcome[:40]})
