"""Metrics (Prometheus, own listener) and traces (OpenTelemetry) — D-028; scheduler tasks that publish
queue depth and retry stalled jobs."""

from __future__ import annotations

import json
import socket
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError

from docextract.db.engine import Database
from docextract.llm.providers.fake import FakeReply
from docextract.observability import metrics, tracing
from docextract.queue import tasks
from docextract.queue.app import QUEUE_EXTRACT, QUEUE_MAINTENANCE

from . import pipelineutil
from .conftest import make_settings

ClientFactory = Callable[..., Awaitable[httpx.AsyncClient]]

_exporter = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def _span_capture() -> None:
    """One SDK tracer provider for the test process (the global can only be set once)."""
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(_exporter))
        trace.set_tracer_provider(provider)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def _sample(name: str, **labels: str) -> float:
    return metrics.REGISTRY.get_sample_value(name, labels) or 0.0


async def test_http_requests_are_counted_by_route_template(make_client: ClientFactory) -> None:
    client = await make_client(make_settings())
    route = "/v1/extractions/{extraction_id}"
    before = _sample("docextract_http_requests_total", method="GET", route=route, status="401")
    response = await client.get(f"/v1/extractions/ext_{uuid.uuid4().hex}")
    assert response.status_code == 401
    assert _sample("docextract_http_requests_total", method="GET", route=route, status="401") == before + 1
    await client.get("/healthz")
    assert _sample("docextract_http_requests_total", method="GET", route="/healthz", status="200") >= 1
    await client.get("/no/such/page")  # the SPA fallback: no route, bounded label
    assert _sample("docextract_http_requests_total", method="GET", route="unmatched", status="404") >= 1


async def test_the_metrics_listener_serves_prometheus_text(make_client: ClientFactory) -> None:
    port = _free_port()
    assert metrics.start_metrics_server(port, "127.0.0.1")
    assert not metrics.start_metrics_server(port, "127.0.0.1")  # once per process
    assert not metrics.start_metrics_server(None)
    client = await make_client(make_settings())
    await client.get("/healthz")
    async with httpx.AsyncClient() as scraper:
        scraped = await scraper.get(f"http://127.0.0.1:{port}/metrics")
    assert scraped.status_code == 200
    assert 'docextract_http_requests_total{method="GET",route="/healthz",status="200"}' in scraped.text
    # The public app never serves metrics.
    assert (await client.get("/metrics")).status_code == 404


async def test_requests_and_llm_calls_are_traced(make_client: ClientFactory) -> None:
    _exporter.clear()
    client = await make_client(make_settings())
    await client.get("/healthz")
    llm = pipelineutil.fake_llm({"extract": ["a"]})
    llm.provider("a").queue("extract", FakeReply({"total": Decimal("1.00")}))
    from docextract.llm.base import ExtractionRequest
    from docextract.llm.router import Budget

    request = ExtractionRequest(
        system="s", prompt="p", pages=(), schema=pipelineutil.TOTAL_SCHEMA, schema_name="extraction", model=""
    )
    await llm.runtime.router.run("extract", request, lambda parsed: parsed, Budget(None))
    spans = {span.name: span for span in _exporter.get_finished_spans()}
    assert "GET /healthz" in spans
    assert spans["GET /healthz"].attributes["http.route"] == "/healthz"
    assert spans["GET /healthz"].attributes["http.response.status_code"] == 200
    assert spans["llm.call"].attributes["llm.provider"] == "a"
    assert spans["llm.call"].attributes["llm.purpose"] == "extract"


def test_tracing_is_configured_only_with_an_otlp_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not tracing.configure_tracing(make_settings(), role="api")
    installed: list[Any] = []
    monkeypatch.setattr(tracing.trace, "set_tracer_provider", installed.append)
    settings = make_settings(otel_exporter_otlp_endpoint="http://127.0.0.1:1/", otel_service_name="dx-test")
    try:
        assert tracing.configure_tracing(settings, role="worker")
        assert not tracing.configure_tracing(settings, role="worker")  # once per process
        resource = installed[0].resource.attributes
        assert (resource["service.name"], resource["docextract.role"]) == ("dx-test", "worker")
    finally:
        tracing.shutdown_tracing()


def test_otel_settings_use_the_standard_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    from docextract.config import Settings

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    settings = Settings(
        database_url=make_settings().database_url,
        secret_key=make_settings().secret_key,
        encryption_master_key=make_settings().encryption_master_key,
    )
    assert settings.otel_exporter_otlp_endpoint == "http://collector:4318"
    assert settings.otel_service_name == "docextract"


async def test_the_heartbeat_publishes_queue_depth(app_db: Database) -> None:
    llm = pipelineutil.fake_llm()
    async with pipelineutil.pipeline_resources(make_settings(), app_db, llm) as res:
        async with app_db.engine.begin() as connection:
            await connection.exec_driver_sql(
                "SELECT procrastinate_defer_jobs_v1(ARRAY[ROW('extract', 'pipeline.process_extraction', 0, NULL, NULL,"
                " '{}'::jsonb, now() + interval '1 day')::procrastinate_job_to_defer_v1])"
            )
        await tasks.heartbeat.func(timestamp=0)  # type: ignore[call-arg]
        assert res is not None
    assert _sample("docextract_queue_jobs", queue=QUEUE_EXTRACT, status="todo") >= 1
    assert _sample("docextract_queue_jobs", queue=QUEUE_MAINTENANCE, status="todo") == 0  # not a worker queue


async def test_the_heartbeat_prints_queue_depth_for_cloudwatch(
    app_db: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    """ECS workers scale on `WorkerJobs` (§3.3): Embedded Metric Format lines, one CloudWatch Logs event each."""
    llm = pipelineutil.fake_llm()
    async with pipelineutil.pipeline_resources(make_settings(), app_db, llm):
        capsys.readouterr()
        await tasks.heartbeat.func(timestamp=0)  # type: ignore[call-arg]
        assert '"_aws"' not in capsys.readouterr().out  # off unless configured
    settings = make_settings(cloudwatch_metrics_namespace="DocExtract/test")
    async with pipelineutil.pipeline_resources(settings, app_db, llm):
        async with app_db.engine.begin() as connection:
            await connection.exec_driver_sql(
                "SELECT procrastinate_defer_jobs_v1(ARRAY[ROW('webhooks', 'webhooks.deliver', 0, NULL, NULL,"
                " '{}'::jsonb, now() + interval '1 day')::procrastinate_job_to_defer_v1])"
            )
        capsys.readouterr()
        await tasks.heartbeat.func(timestamp=0)  # type: ignore[call-arg]
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith('{"_aws"')]
    total = next(doc for doc in lines if "WorkerJobs" in doc)
    assert total["_aws"]["CloudWatchMetrics"] == [
        {"Namespace": "DocExtract/test", "Dimensions": [[]], "Metrics": [{"Name": "WorkerJobs", "Unit": "Count"}]}
    ]
    assert total["WorkerJobs"] >= 1
    per_queue = {doc["Queue"]: doc for doc in lines if "Queue" in doc}
    assert set(per_queue) == {"extract", "webhooks", "email"}
    assert per_queue["webhooks"]["Waiting"] >= 1
    assert per_queue["webhooks"]["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [["Queue"]]
    with pytest.raises(ValidationError):
        make_settings(cloudwatch_metrics_namespace="bad namespace with spaces")


@dataclass
class _Job:
    queue: str
    id: int = 1


@dataclass
class _Manager:
    stalled: list[_Job]
    retried: list[_Job] = field(default_factory=list)
    asked: dict[str, Any] = field(default_factory=dict)

    async def get_stalled_jobs(self, **kwargs: Any) -> list[_Job]:
        self.asked = kwargs
        return self.stalled

    async def retry_job(self, job: _Job) -> None:
        self.retried.append(job)


async def test_stalled_jobs_of_worker_queues_are_retried() -> None:
    manager = _Manager([_Job(QUEUE_EXTRACT), _Job("email"), _Job(QUEUE_MAINTENANCE)])

    @dataclass
    class _App:
        job_manager: _Manager

    @dataclass
    class _Context:
        app: _App

    retried = await tasks.retry_stalled_jobs.func(_Context(_App(manager)), timestamp=0)  # type: ignore[arg-type]
    assert retried == 2
    assert [job.queue for job in manager.retried] == [QUEUE_EXTRACT, "email"]
    assert manager.asked == {"seconds_since_heartbeat": tasks.STALLED_AFTER_S}


def test_the_grafana_dashboard_queries_only_metrics_that_exist() -> None:
    """deploy/grafana/docextract.json stays in step with observability/metrics.py."""
    import json
    import re
    from pathlib import Path

    from docextract.observability.metrics import REGISTRY

    dashboard = json.loads((Path(__file__).resolve().parents[2] / "deploy" / "grafana" / "docextract.json").read_text())
    expressions = [
        target["expr"] for panel in dashboard["panels"] for target in panel.get("targets", []) if target.get("expr")
    ]
    assert expressions
    queried = {
        re.sub(r"_(bucket|sum|count)$", "", name)
        for expr in expressions
        for name in re.findall(r"docextract_\w+", expr)
    }
    exported = set()
    for collector in REGISTRY._collector_to_names:
        for metric in collector.describe():
            exported.add(metric.name)
            exported.add(metric.name + "_total")
    assert queried - exported == set(), f"the dashboard queries unknown metrics: {sorted(queried - exported)}"
    assert {panel["id"] for panel in dashboard["panels"]} == set(range(1, len(dashboard["panels"]) + 1))
