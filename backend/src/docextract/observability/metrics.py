"""Prometheus metrics (prometheus-client, D-028).

Every role (api, worker, scheduler, all) serves its own registry on `DOCEXTRACT_METRICS_PORT` from a
separate listener (`start_metrics_server`), never on the public port. Recording is cheap and always on;
without the port nothing is exposed.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, start_http_server

from docextract.logs import get_logger

log = get_logger("docextract.metrics")

REGISTRY = CollectorRegistry(auto_describe=True)

HTTP_REQUESTS = Counter(
    "docextract_http_requests_total",
    "HTTP requests by method, route template and status code.",
    ["method", "route", "status"],
    registry=REGISTRY,
)
HTTP_LATENCY = Histogram(
    "docextract_http_request_duration_seconds",
    "HTTP request latency by route template.",
    ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
    registry=REGISTRY,
)
LLM_CALLS = Counter(
    "docextract_llm_calls_total",
    "LLM calls by purpose, provider, model, status (ok/error/skipped) and error class.",
    ["purpose", "provider", "model", "status", "error_class"],
    registry=REGISTRY,
)
LLM_LATENCY = Histogram(
    "docextract_llm_call_duration_seconds",
    "LLM call latency.",
    ["provider", "model"],
    buckets=(0.5, 1, 2, 4, 8, 15, 30, 60, 120),
    registry=REGISTRY,
)
LLM_COST = Counter(
    "docextract_llm_cost_usd_total", "LLM spend in USD (pricing.yaml).", ["provider", "model"], registry=REGISTRY
)
LLM_TOKENS = Counter(
    "docextract_llm_tokens_total",
    "LLM tokens by direction (input, cached_input, output, reasoning).",
    ["provider", "model", "direction"],
    registry=REGISTRY,
)
FALLBACKS = Counter(
    "docextract_llm_fallbacks_total", "Results produced by a fallback route entry.", ["purpose"], registry=REGISTRY
)
BREAKER_STATE = Gauge(
    "docextract_llm_breaker_state",
    "Circuit breaker state per provider/model in this process: 0 closed, 1 half-open, 2 open.",
    ["provider", "model"],
    registry=REGISTRY,
)
EXTRACTIONS = Counter(
    "docextract_extractions_finished_total",
    "Extractions finished by the pipeline, by final status and failure code.",
    ["status", "failure_code"],
    registry=REGISTRY,
)
EXTRACTIONS_DEFERRED = Counter(
    "docextract_extractions_deferred_total",
    "Extraction jobs re-scheduled instead of processed (reason: concurrency, unavailable, busy).",
    ["reason"],
    registry=REGISTRY,
)
PIPELINE_DURATION = Histogram(
    "docextract_pipeline_duration_seconds",
    "Wall time of one pipeline run (claim to persist).",
    buckets=(1, 2.5, 5, 10, 20, 30, 60, 120, 300, 600),
    registry=REGISTRY,
)
PAGES = Counter("docextract_pages_processed_total", "Pages preprocessed, by route.", ["route"], registry=REGISTRY)
QUEUE_JOBS = Gauge(
    "docextract_queue_jobs",
    "Jobs in the queue by queue name and status (published by the scheduler; autoscaling signal).",
    ["queue", "status"],
    registry=REGISTRY,
)

WEBHOOK_DELIVERIES = Counter(
    "docextract_webhook_deliveries_total",
    "Webhook delivery attempts by event and outcome (succeeded, retrying, failed, cancelled).",
    ["event", "outcome"],
    registry=REGISTRY,
)
WEBHOOK_LATENCY = Histogram(
    "docextract_webhook_attempt_duration_seconds",
    "Webhook HTTP attempt duration.",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
    registry=REGISTRY,
)

LEDGER_VIOLATIONS = Gauge(
    "docextract_credit_ledger_violations",
    "Organizations whose credit ledger broke an invariant at the last nightly check, by kind.",
    ["kind"],
    registry=REGISTRY,
)
BILLING_EVENTS = Counter(
    "docextract_billing_events_total",
    "Payment provider events by outcome (processed, ignored, unmatched, duplicate).",
    ["outcome"],
    registry=REGISTRY,
)

_BREAKER_VALUES = {"closed": 0, "half_open": 1, "open": 2}
_started: set[int] = set()


def breaker_state(provider: str, model: str, state: str) -> None:
    BREAKER_STATE.labels(provider, model).set(_BREAKER_VALUES.get(state, 0))


def start_metrics_server(port: int | None, host: str = "0.0.0.0") -> bool:  # noqa: S104 - container listener
    """Serve /metrics on `port` (once per process); False when disabled or already running."""
    if port is None or port in _started:
        return False
    start_http_server(port, addr=host, registry=REGISTRY)
    _started.add(port)
    log.info("metrics_listening", port=port)
    return True
