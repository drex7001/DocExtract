"""Load test and provider-outage simulation (ARCHITECTURE.md §18, §20 M11). `scripts/load-test.sh` runs the whole thing;
this file holds its three parts:

    mock-llm --port P          an OpenAI-compatible Chat Completions server answering any template's JSON schema, with
                               a control endpoint that switches it to failing (503) or hanging — the "provider"
    seed --orgs N              N organizations with a live API key each (JSON on stdout)
    run --api URL --keys F ... the scenario: N concurrent uploads spread over the organizations; once a quarter of them
                               are done the primary provider starts failing; every document must still finish (on the
                               fallback), the primary's breaker must open, and — after the provider recovers — close
                               again so new documents use the primary. Writes a report (Markdown + JSON) and exits 1
                               when a check fails.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DOCUMENT = ROOT / "eval" / "seed" / "born-digital" / "document.pdf"
TERMINAL = {"completed", "needs_review", "failed"}

# --- the mock provider -------------------------------------------------------------------------------------------


def sample(schema: dict[str, Any]) -> Any:
    """A value the (strict, portable-translated) schema accepts: nullable fields filled, every property present."""
    types = schema.get("type")
    if "anyOf" in schema:
        options = [option for option in schema["anyOf"] if option.get("type") != "null"]
        return sample(options[0]) if options else None
    if isinstance(types, list):
        concrete = [kind for kind in types if kind != "null"]
        return sample({**schema, "type": concrete[0]}) if concrete else None
    if "enum" in schema:
        return schema["enum"][0]
    if types == "object":
        return {key: sample(child) for key, child in schema.get("properties", {}).items()}
    if types == "array":
        return [sample(schema.get("items", {}))]
    if types == "number":
        return 10.5
    if types == "integer":
        return 1
    if types == "boolean":
        return False
    if schema.get("format") == "date":
        return "2026-10-01"
    return "LOAD-TEST"


def mock_app() -> Any:
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    state: dict[str, Any] = {"mode": "ok", "latency": (0.2, 0.6), "calls": Counter()}

    async def completions(request: Request) -> JSONResponse:
        body = await request.json()
        mode = state["mode"]
        state["calls"][mode] += 1
        if mode == "error":
            return JSONResponse({"error": {"message": "overloaded (simulated)", "type": "server_error"}}, 503)
        if mode == "hang":
            await asyncio.sleep(3600)
        await asyncio.sleep(random.uniform(*state["latency"]))  # noqa: S311 - simulated latency
        response_format = body.get("response_format") or {}
        schema = (response_format.get("json_schema") or {}).get("schema") or {"type": "object", "properties": {}}
        content = json.dumps(sample(schema))
        return JSONResponse(
            {
                "id": f"chatcmpl-{random.getrandbits(48):x}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": body.get("model", "mock"),
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 1500, "completion_tokens": 300, "total_tokens": 1800},
            }
        )

    async def control(request: Request) -> JSONResponse:
        if request.method == "POST":
            body = await request.json()
            state["mode"] = body.get("mode", state["mode"])
            if "latency_ms" in body:
                low, high = body["latency_ms"]
                state["latency"] = (low / 1000, high / 1000)
        return JSONResponse({"mode": state["mode"], "calls": dict(state["calls"])})

    return Starlette(
        routes=[
            Route("/v1/chat/completions", completions, methods=["POST"]),
            Route("/_control", control, methods=["GET", "POST"]),
        ]
    )


def serve_mock(port: int) -> None:
    import uvicorn

    uvicorn.run(mock_app(), host="127.0.0.1", port=port, log_level="warning")


# --- seeding -----------------------------------------------------------------------------------------------------


async def seed(orgs: int) -> list[dict[str, str]]:
    from docextract import clock
    from docextract.auth.api_keys import generate_key
    from docextract.auth.bootstrap import create_admin
    from docextract.auth.models import ApiKey
    from docextract.config import get_settings
    from docextract.db.engine import app_database
    from docextract.db.rls import scoped_session
    from docextract.ids import uuid7

    db = app_database(get_settings())
    keys = []
    try:
        for index in range(orgs):
            admin = await create_admin(
                db,
                email=f"load{index}@example.com",
                name=f"Load {index}",
                password="load-test-password",  # noqa: S106 - throwaway local accounts
                org_name=f"Load {index}",
            )
            assert admin.organization is not None
            new = generate_key("live")
            async with scoped_session(db, org_id=admin.organization.id, user_id=admin.user_id) as session:
                session.add(
                    ApiKey(
                        id=uuid7(),
                        organization_id=admin.organization.id,
                        name="Load test",
                        mode="live",
                        prefix=new.prefix,
                        hash=new.hash,
                        scopes=["extractions:write", "extractions:read", "templates:read"],
                        created_by=admin.user_id,
                        created_at=clock.utcnow(),
                    )
                )
            keys.append({"org": admin.organization.slug, "key": new.key})
    finally:
        await db.dispose()
    return keys


# --- the scenario ------------------------------------------------------------------------------------------------


@dataclass
class Report:
    uploads: int
    organizations: int
    accepted: int = 0
    upload_errors: Counter[str] = field(default_factory=Counter)
    upload_latency_ms: dict[str, float] = field(default_factory=dict)
    statuses: Counter[str] = field(default_factory=Counter)
    failure_codes: Counter[str] = field(default_factory=Counter)
    seconds_to_all_finished: float | None = None
    outage_started_after_finished: int = 0  # the primary's successful calls before it failed
    primary_calls: dict[str, int] = field(default_factory=dict)
    secondary_calls: dict[str, int] = field(default_factory=dict)
    fallbacks: float = 0
    breaker_opened: bool = False
    recovered: dict[str, Any] = field(default_factory=dict)
    checks: dict[str, bool] = field(default_factory=dict)

    def markdown(self) -> str:
        lines = [
            "| | |",
            "|---|---|",
            f"| Uploads (concurrent) | {self.uploads} over {self.organizations} organizations |",
            f"| Accepted (202) | {self.accepted} |",
            f"| Upload errors | {dict(self.upload_errors) or 'none'} |",
            "| Upload latency p50 / p95 / max | "
            + " / ".join(f"{self.upload_latency_ms.get(k, 0):.0f} ms" for k in ("p50", "p95", "max"))
            + " |",
            f"| Final statuses | {dict(self.statuses)} |",
            f"| Failure codes | {dict(self.failure_codes) or 'none'} |",
            f"| All finished after | {self.seconds_to_all_finished:.1f} s |"
            if self.seconds_to_all_finished is not None
            else "| All finished after | not all finished |",
            f"| Outage started after | the primary had answered {self.outage_started_after_finished} calls |",
            f"| Primary calls | {self.primary_calls} |",
            f"| Fallback calls | {self.secondary_calls} |",
            f"| Results from a fallback entry | {self.fallbacks:.0f} |",
            f"| Primary breaker opened | {'yes' if self.breaker_opened else 'no'} |",
            f"| After recovery | {self.recovered} |",
            "",
            "| Check | Result |",
            "|---|---|",
            *(f"| {name} | {'pass' if ok else '**FAIL**'} |" for name, ok in self.checks.items()),
        ]
        return "\n".join(lines)


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))]


async def _control(client: Any, url: str, **body: Any) -> dict[str, Any]:
    response = await (client.post(f"{url}/_control", json=body) if body else client.get(f"{url}/_control"))
    response.raise_for_status()
    result: dict[str, Any] = response.json()
    return result


async def _metric_sum(client: Any, urls: list[str], name: str) -> float:
    total = 0.0
    for url in urls:
        text = (await client.get(f"{url}/metrics")).text
        for line in text.splitlines():
            if line.startswith(name) and not line.startswith("#"):
                total += float(line.rsplit(" ", 1)[1])
    return total


async def _breaker_state(admin_url: str, provider: str) -> list[str]:
    import asyncpg

    connection = await asyncpg.connect(admin_url.replace("postgresql+asyncpg", "postgresql"))
    try:
        rows = await connection.fetch("SELECT state FROM provider_health WHERE provider = $1", provider)
    finally:
        await connection.close()
    return [row["state"] for row in rows]


async def _upload(client: Any, key: str, data: bytes, index: int) -> tuple[str | None, float, str | None]:
    started = time.monotonic()
    try:
        response = await client.post(
            "/v1/extractions",
            headers={"Authorization": f"Bearer {key}", "Idempotency-Key": f"load-{index}-{time.time_ns()}"},
            files={"file": (f"load-{index}.pdf", data, "application/pdf")},
            data={"template": "invoice"},
        )
    except Exception as exc:  # a transport failure is a finding, not a crash
        return None, (time.monotonic() - started) * 1000, type(exc).__name__
    elapsed = (time.monotonic() - started) * 1000
    if response.status_code != 202:
        return None, elapsed, str(response.status_code)
    return str(response.json()["id"]), elapsed, None


async def _wait_all(client: Any, owned: dict[str, str], deadline: float) -> dict[str, Any]:
    final: dict[str, Any] = {}
    while time.monotonic() < deadline:
        pending = [extraction for extraction in owned if extraction not in final]
        if not pending:
            break
        for extraction in pending:
            response = await client.get(
                f"/v1/extractions/{extraction}", headers={"Authorization": f"Bearer {owned[extraction]}"}
            )
            body = response.json()
            if body.get("status") in TERMINAL:
                final[extraction] = body
        await asyncio.sleep(1.0)
    return final


async def run(args: argparse.Namespace, keys: list[str], data: bytes) -> Report:
    import httpx

    report = Report(uploads=args.uploads, organizations=len(keys))
    metrics_urls = [url for url in args.metrics.split(",") if url]
    async with (
        httpx.AsyncClient(base_url=args.api, timeout=120) as client,
        httpx.AsyncClient(timeout=10) as plain,
    ):
        # Real models take seconds per document; the mocks answer in 1-2.5 s.
        await _control(plain, args.primary, mode="ok", latency_ms=[1000, 2500])
        await _control(plain, args.secondary, mode="ok", latency_ms=[1000, 2500])
        fallbacks_before = await _metric_sum(plain, metrics_urls, "docextract_llm_fallbacks_total")

        outage_at = args.uploads // 4

        async def outage_after_a_quarter() -> None:
            """The primary fails once it has answered a quarter of the documents (its own count: deterministic)."""
            while True:
                calls = (await _control(plain, args.primary))["calls"]
                if calls.get("ok", 0) >= outage_at:
                    await _control(plain, args.primary, mode="error")
                    report.outage_started_after_finished = calls.get("ok", 0)
                    return
                await asyncio.sleep(0.1)

        outage_task = asyncio.create_task(outage_after_a_quarter())

        started = time.monotonic()
        results = await asyncio.gather(
            *(_upload(client, keys[index % len(keys)], data, index) for index in range(args.uploads))
        )
        latencies = [elapsed for _, elapsed, _ in results]
        report.upload_latency_ms = {
            "p50": statistics.median(latencies),
            "p95": _percentile(latencies, 0.95),
            "max": max(latencies),
        }
        owned = {
            extraction: keys[index % len(keys)]
            for index, (extraction, _, _) in enumerate(results)
            if extraction is not None
        }
        report.accepted = len(owned)
        report.upload_errors = Counter(error for _, _, error in results if error is not None)

        final = await _wait_all(client, owned, time.monotonic() + args.timeout)
        outage_task.cancel()
        if len(final) == len(owned):
            report.seconds_to_all_finished = time.monotonic() - started
        report.statuses = Counter(body["status"] for body in final.values())
        report.statuses["unfinished"] = len(owned) - len(final)
        report.failure_codes = Counter(
            (body.get("error") or {}).get("code", "?") for body in final.values() if body["status"] == "failed"
        )
        report.primary_calls = (await _control(plain, args.primary))["calls"]
        report.secondary_calls = (await _control(plain, args.secondary))["calls"]
        report.fallbacks = await _metric_sum(plain, metrics_urls, "docextract_llm_fallbacks_total") - fallbacks_before
        report.breaker_opened = "open" in await _breaker_state(args.admin_url, "primary")

        # Recovery: the provider comes back; once the breaker's open window (60 s) passes a probe closes it and new
        # documents are served by the primary again.
        await _control(plain, args.primary, mode="ok")
        primary_ok_before = report.primary_calls.get("ok", 0)
        await asyncio.sleep(args.recovery_wait)
        again = await asyncio.gather(*(_upload(client, keys[0], data, 10_000 + index) for index in range(10)))
        again_owned = {extraction: keys[0] for extraction, _, _ in again if extraction is not None}
        again_final = await _wait_all(client, again_owned, time.monotonic() + args.timeout)
        primary_after = (await _control(plain, args.primary))["calls"].get("ok", 0)
        report.recovered = {
            "documents": len(again_final),
            "primary_calls": primary_after - primary_ok_before,
            "breaker": sorted(set(await _breaker_state(args.admin_url, "primary"))),
        }

    report.checks = {
        f"all {args.uploads} uploads accepted (202)": report.accepted == args.uploads,
        "no upload failed with 5xx or a transport error": not report.upload_errors,
        "every document finished": report.statuses["unfinished"] == 0,
        "no document failed for provider reasons": not (
            report.failure_codes.keys() & {"provider_unavailable", "extraction_failed"}
        ),
        "the primary failed during the run": report.primary_calls.get("error", 0) > 0,
        "the fallback provider answered": report.secondary_calls.get("ok", 0) > 0,
        "results came from a fallback entry": report.fallbacks > 0,
        "the primary's breaker opened": report.breaker_opened,
        "after recovery the primary serves again": report.recovered.get("primary_calls", 0) > 0
        and report.recovered.get("documents") == len(again_owned),
    }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    mock = commands.add_parser("mock-llm")
    mock.add_argument("--port", type=int, required=True)
    seeding = commands.add_parser("seed")
    seeding.add_argument("--orgs", type=int, default=5)
    scenario = commands.add_parser("run")
    scenario.add_argument("--api", required=True)
    scenario.add_argument("--keys", required=True)
    scenario.add_argument("--primary", required=True)
    scenario.add_argument("--secondary", required=True)
    scenario.add_argument("--metrics", default="", help="Comma-separated worker metrics URLs.")
    scenario.add_argument("--admin-url", required=True, help="Admin database URL (reads provider_health).")
    scenario.add_argument("--uploads", type=int, default=100)
    scenario.add_argument("--timeout", type=float, default=360.0)
    scenario.add_argument("--recovery-wait", type=float, default=75.0)
    scenario.add_argument("--report", default=None)
    args = parser.parse_args()
    if args.command == "mock-llm":
        serve_mock(args.port)
    elif args.command == "seed":
        print(json.dumps(asyncio.run(seed(args.orgs))))
    else:
        keys = [entry["key"] for entry in json.loads(Path(args.keys).read_text())]
        report = asyncio.run(run(args, keys, DOCUMENT.read_bytes()))
        markdown = report.markdown()
        print(markdown)
        if args.report:
            plain = {key: dict(value) if isinstance(value, Counter) else value for key, value in vars(report).items()}
            Path(args.report).write_text(json.dumps(plain, indent=2, default=str))
            Path(args.report).with_suffix(".md").write_text(markdown + "\n")
        sys.exit(0 if all(report.checks.values()) else 1)


if __name__ == "__main__":
    main()
