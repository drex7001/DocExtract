"""OpenAI-compatible servers (vLLM, Ollama, OpenRouter, LiteLLM-free gateways, Azure OpenAI via
base URL): Chat Completions through the official `openai` SDK.

Options (llm.yaml `providers.<name>.options`):
- `structured_outputs` (default true): `response_format: json_schema` (strict); false → JSON mode
  with the schema in the system prompt, and the router validates the output;
- `images` (default true): false for text-only models — pages then go as text only.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx2
import openai

from docextract.llm.base import (
    ExtractionRequest,
    ProviderOutputTruncatedError,
    ProviderRefusalError,
    ProviderResult,
    ProviderSpec,
    Usage,
)
from docextract.llm.providers.common import ImageBlock, elapsed_ms, user_blocks
from docextract.llm.providers.openai import map_openai_error
from docextract.llm.schema_translate import for_openai_compat


def _usage(usage: Any) -> Usage:
    if usage is None:
        return Usage()
    prompt_details = getattr(usage, "prompt_tokens_details", None)
    completion_details = getattr(usage, "completion_tokens_details", None)
    return Usage(
        input_tokens=usage.prompt_tokens or 0,
        output_tokens=usage.completion_tokens or 0,
        reasoning_tokens=(getattr(completion_details, "reasoning_tokens", 0) or 0) if completion_details else 0,
        cached_tokens=(getattr(prompt_details, "cached_tokens", 0) or 0) if prompt_details else 0,
    )


class OpenAICompatProvider:
    type = "openai_compat"

    def __init__(self, spec: ProviderSpec, *, http_client: httpx2.AsyncClient | None = None) -> None:
        self.name = spec.name
        self.structured_outputs = bool(spec.options.get("structured_outputs", True))
        self.images = bool(spec.options.get("images", True))
        self.client = openai.AsyncOpenAI(
            api_key=spec.api_key or "not-needed",  # local servers usually take none; the SDK requires one
            base_url=spec.base_url,
            max_retries=0,
            http_client=http_client,
        )

    async def extract(self, request: ExtractionRequest) -> ProviderResult:
        translated = for_openai_compat(request.schema, structured_outputs=self.structured_outputs)
        system = request.system
        if translated.mode == "json_schema":
            response_format: dict[str, Any] = {
                "type": "json_schema",
                "json_schema": {"name": request.schema_name, "schema": translated.schema, "strict": True},
            }
        else:
            response_format = {"type": "json_object"}
            system += "\n\nAnswer with one JSON object that matches this JSON Schema exactly:\n" + json.dumps(
                translated.schema, ensure_ascii=False
            )
        content: list[dict[str, Any]] = []
        for block in user_blocks(request, images=self.images):
            if isinstance(block, ImageBlock):
                content.append({"type": "image_url", "image_url": {"url": block.data_uri, "detail": block.detail}})
            else:
                content.append({"type": "text", "text": block.text})
        started = time.monotonic()
        try:
            completions: Any = self.client.chat.completions  # the SDK's overloads can't see our dicts
            response = await completions.create(
                model=request.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": content}],
                response_format=response_format,
                max_tokens=request.max_output_tokens,
                timeout=request.timeout_s,
            )
        except Exception as exc:
            raise map_openai_error(exc) from exc
        usage = _usage(response.usage)
        if not response.choices:
            raise ProviderOutputTruncatedError("the server returned no choices", usage=usage)
        choice = response.choices[0]
        if getattr(choice.message, "refusal", None):
            raise ProviderRefusalError(f"model refused: {choice.message.refusal}", usage=usage)
        if choice.finish_reason == "content_filter":
            raise ProviderRefusalError("output blocked by the content filter", usage=usage)
        if choice.finish_reason == "length":
            raise ProviderOutputTruncatedError("output hit max_tokens", usage=usage)
        return ProviderResult(
            json_text=choice.message.content or "",
            usage=usage,
            model=response.model or request.model,
            latency_ms=elapsed_ms(started),
            strict=translated.strict,
        )

    async def ping(self, model: str) -> None:
        try:
            await self.client.chat.completions.create(
                model=model, messages=[{"role": "user", "content": "Reply with OK."}], max_tokens=1, timeout=20
            )
        except Exception as exc:
            raise map_openai_error(exc) from exc

    async def aclose(self) -> None:
        await self.client.close()
