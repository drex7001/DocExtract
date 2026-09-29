"""OpenTelemetry traces (D-028). Code always uses the OpenTelemetry API (`tracer`), which is a no-op
until `configure_tracing` installs an SDK provider — only when `OTEL_EXPORTER_OTLP_ENDPOINT` (the
standard OpenTelemetry variable, read by the exporter together with the other `OTEL_*` settings) is
set. Spans: HTTP requests, pipeline stages, LLM calls."""

from __future__ import annotations

from typing import Any

from opentelemetry import trace

from docextract import __version__
from docextract.config import Settings
from docextract.logs import get_logger

log = get_logger("docextract.tracing")
tracer = trace.get_tracer("docextract", __version__)

_provider: Any = None


def configure_tracing(settings: Settings, *, role: str) -> bool:
    """Install the SDK tracer provider with an OTLP/HTTP exporter; False when tracing is off."""
    global _provider
    if settings.otel_exporter_otlp_endpoint is None or _provider is not None:
        return False
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create(
        {
            "service.name": settings.otel_service_name,
            "service.version": __version__,
            "deployment.environment": settings.deployment_mode,
            "docextract.role": role,
        }
    )
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    _provider = provider
    log.info("tracing_enabled", endpoint=settings.otel_exporter_otlp_endpoint, role=role)
    return True


def shutdown_tracing() -> None:
    global _provider
    if _provider is not None:
        _provider.shutdown()
        _provider = None
