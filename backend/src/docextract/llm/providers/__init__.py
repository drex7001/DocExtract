"""Provider adapters (§10.1): thin wrappers over the official SDKs, one per provider type. SDKs are
imported lazily so a deployment only loads the ones its llm.yaml uses."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from docextract.llm.base import ExtractionProvider, ProviderSpec


def build_provider(
    spec: ProviderSpec, *, canned_dir: Path | None = None, http_client: Any = None
) -> ExtractionProvider:
    if spec.type == "fake":
        from docextract.llm.providers.fake import FakeProvider

        return FakeProvider(spec.name, canned_dir=canned_dir)
    if spec.type == "openai":
        from docextract.llm.providers.openai import OpenAIProvider

        return OpenAIProvider(spec, http_client=http_client)
    if spec.type == "anthropic":
        from docextract.llm.providers.anthropic import AnthropicProvider

        return AnthropicProvider(spec, http_client=http_client)
    if spec.type == "gemini":
        from docextract.llm.providers.gemini import GeminiProvider

        return GeminiProvider(spec, http_client=http_client)
    if spec.type == "openai_compat":
        from docextract.llm.providers.openai_compat import OpenAICompatProvider

        return OpenAICompatProvider(spec, http_client=http_client)
    raise ValueError(f"unknown provider type {spec.type!r}")
