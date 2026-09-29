"""One process's LLM runtime: resolved configuration, provider clients, breakers and the router.

Workers open it once (`queue/resources.py`) with breakers shared through Postgres; `docextract eval`
and tests use an in-memory breaker store.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from docextract.config import Settings
from docextract.llm.base import ExtractionProvider
from docextract.llm.breakers import BreakerBoard, BreakerStore, MemoryBreakerStore
from docextract.llm.config import LLMConfig, load_llm_config
from docextract.llm.providers import build_provider
from docextract.llm.router import Router
from docextract.logs import get_logger

log = get_logger("docextract.llm")


@dataclass
class LLMRuntime:
    config: LLMConfig
    providers: dict[str, ExtractionProvider]
    breakers: BreakerBoard
    router: Router

    async def aclose(self) -> None:
        for provider in self.providers.values():
            try:
                await provider.aclose()
            except Exception as exc:  # closing is best effort
                log.warning("llm_provider_close_failed", provider=provider.name, error=str(exc))


def build_runtime(
    config: LLMConfig,
    *,
    store: BreakerStore | None = None,
    canned_dir: Path | None = None,
    http_client: Any = None,
) -> LLMRuntime:
    used = {entry.provider for entry in config.entries()}
    providers = {
        name: build_provider(spec, canned_dir=canned_dir, http_client=http_client)
        for name, spec in config.providers.items()
        if name in used
    }
    breakers = BreakerBoard(store or MemoryBreakerStore())
    return LLMRuntime(config, providers, breakers, Router(config, providers, breakers))


def open_runtime(settings: Settings, *, store: BreakerStore | None = None) -> LLMRuntime:
    config = load_llm_config(settings)
    for note in config.notes:
        log.info("llm_route_note", note=note)
    if config.auto_fake:
        log.warning(
            "llm_no_provider",
            message="No LLM provider is configured: extractions use the Fake provider and come back empty. "
            "Set DOCEXTRACT_OPENAI_API_KEY (or another provider) — see docs-site/llm.md.",
        )
    return build_runtime(config, store=store, canned_dir=settings.fake_llm_dir)
