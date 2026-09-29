"""Helpers for LLM and pipeline tests: a tiny template, seed fixtures, an LLM runtime of scripted Fake
providers, and running the pipeline worker on an uploaded extraction."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

from docextract import jsonutil
from docextract.config import SEED_FIXTURES_DIR, Settings
from docextract.db.engine import Database
from docextract.extractions.models import Extraction, ExtractionResult
from docextract.llm.base import ProviderSpec, Purpose
from docextract.llm.breakers import BreakerBoard, BreakerStore, MemoryBreakerStore
from docextract.llm.config import LLMConfig, ModelPrice, Policy, Pricing, RouteEntry
from docextract.llm.models import LlmCall
from docextract.llm.providers.fake import FakeProvider
from docextract.llm.router import Router
from docextract.llm.runtime import LLMRuntime
from docextract.pipeline import worker
from docextract.queue.resources import WorkerResources, worker_resources
from docextract.storage import BlobStore
from docextract.templates.compiler import compile_schema
from docextract.templates.definition import TemplateDefinition

TOTAL_DEFINITION = TemplateDefinition.model_validate(
    {
        "name": "Total",
        "document_type": "receipt",
        "fields": [{"key": "total", "type": "money", "required": True}],
    }
)
TOTAL_SCHEMA = compile_schema(TOTAL_DEFINITION)


def seed_document(case: str) -> bytes:
    return next((SEED_FIXTURES_DIR / case).glob("document.*")).read_bytes()


def seed_expected(case: str) -> dict[str, Any]:
    data: dict[str, Any] = jsonutil.loads((SEED_FIXTURES_DIR / case / "expected.json").read_bytes())
    return data


def seed_path(case: str) -> Path:
    return next((SEED_FIXTURES_DIR / case).glob("document.*"))


@dataclass
class FakeLLM:
    """A runtime whose providers `a`, `b` (… ) are scripted Fake providers answering canned seed
    fixtures by default."""

    runtime: LLMRuntime

    def provider(self, name: str) -> FakeProvider:
        provider = self.runtime.providers[name]
        assert isinstance(provider, FakeProvider)
        return provider


def fake_llm(
    routes: dict[Purpose, list[str]] | None = None,
    *,
    store: BreakerStore | None = None,
    cap: Decimal | None = Decimal("0.05"),
    price: ModelPrice | None = None,
) -> FakeLLM:
    routes = routes or {"classify": ["a"], "extract": ["a", "b"], "escalate": ["a"]}
    names = sorted({name for entries in routes.values() for name in entries})
    providers = {name: FakeProvider(name, canned_dir=SEED_FIXTURES_DIR) for name in names}
    config = LLMConfig(
        providers={name: ProviderSpec(name, "fake") for name in names},
        routes={
            purpose: tuple(RouteEntry(provider=n, model=f"m-{n}") for n in entries)
            for purpose, entries in routes.items()
        },
        policy=Policy(per_document_cost_cap_usd=cap),
        pricing=Pricing({name: {f"m-{name}": price} for name in names} if price else {}),
        certified_models_only=False,
    )
    breakers = BreakerBoard(store or MemoryBreakerStore())
    runtime = LLMRuntime(config, dict(providers), breakers, Router(config, providers, breakers, sleep=_no_sleep))
    return FakeLLM(runtime)


async def _no_sleep(seconds: float) -> None:
    return None


@asynccontextmanager
async def pipeline_resources(
    settings: Settings, app_db: Database, llm: FakeLLM, *, blob_store: BlobStore | None = None
) -> AsyncIterator[WorkerResources]:
    async with worker_resources(settings, db=app_db, llm=llm.runtime, blob_store=blob_store) as res:
        yield res


async def run_pipeline(
    res: WorkerResources, org_id: uuid.UUID, extraction_id: uuid.UUID, *, final: bool = True
) -> None:
    await worker.process_extraction(res, org_id, extraction_id, final_attempt=final)


async def extraction_row(admin_db: Database, extraction_id: uuid.UUID) -> Extraction:
    async with admin_db.sessionmaker() as session:
        row = (await session.execute(select(Extraction).where(Extraction.id == extraction_id))).scalar_one()
        return row


async def results_of(admin_db: Database, extraction_id: uuid.UUID) -> dict[str, ExtractionResult]:
    async with admin_db.sessionmaker() as session:
        rows = (
            await session.execute(
                select(ExtractionResult)
                .where(ExtractionResult.extraction_id == extraction_id)
                .order_by(ExtractionResult.created_at)
            )
        ).scalars()
        return {row.kind: row for row in rows}


async def calls_of(admin_db: Database, extraction_id: uuid.UUID) -> list[LlmCall]:
    async with admin_db.sessionmaker() as session:
        rows = await session.execute(
            select(LlmCall).where(LlmCall.extraction_id == extraction_id).order_by(LlmCall.created_at, LlmCall.id)
        )
        return list(rows.scalars())


async def pending_jobs(admin_db: Database, extraction_id: uuid.UUID) -> list[dict[str, Any]]:
    async with admin_db.engine.connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT id, status::text AS status, scheduled_at FROM procrastinate_jobs "
                "WHERE args->>'extraction_id' = :id AND status = 'todo' ORDER BY id"
            ),
            {"id": str(extraction_id)},
        )
        return [dict(row._mapping) for row in rows]
