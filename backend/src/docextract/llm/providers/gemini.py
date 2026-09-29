"""Gemini adapter: `google-genai` `generate_content` with `response_json_schema` (JSON Schema dialect,
see schema_translate). `reasoning` in llm.yaml maps to the model's thinking level."""

from __future__ import annotations

import time
from typing import Any

import httpx
from google import genai
from google.genai import errors, types

from docextract.llm.base import (
    ExtractionRequest,
    ProviderAuthError,
    ProviderConnectionError,
    ProviderError,
    ProviderInvalidRequestError,
    ProviderModelUnavailableError,
    ProviderOutputTruncatedError,
    ProviderRateLimitedError,
    ProviderRefusalError,
    ProviderResult,
    ProviderServerError,
    ProviderSpec,
    ProviderTimeoutError,
    Usage,
)
from docextract.llm.providers.common import ImageBlock, elapsed_ms, user_blocks
from docextract.llm.schema_translate import for_gemini

_BLOCKED = frozenset({"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"})


def map_gemini_error(exc: Exception) -> ProviderError:
    if isinstance(exc, errors.APIError):
        status = int(exc.code or 0)
        message = f"{status}: {exc.message or exc}"
        if status == 429:
            return ProviderRateLimitedError(message, status_code=status)
        if status in (401, 403):
            return ProviderAuthError(message, status_code=status)
        if status == 404:
            return ProviderModelUnavailableError(message, status_code=status)
        if status in (408, 504):
            return ProviderTimeoutError(message, status_code=status)
        if status >= 500:
            return ProviderServerError(message, status_code=status)
        return ProviderInvalidRequestError(message, status_code=status)
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return ProviderTimeoutError(str(exc) or "timed out")
    if isinstance(exc, httpx.TransportError):
        return ProviderConnectionError(str(exc))
    return ProviderError(f"{type(exc).__name__}: {exc}")


def _usage(metadata: Any) -> Usage:
    if metadata is None:
        return Usage()
    thoughts = int(getattr(metadata, "thoughts_token_count", 0) or 0)
    return Usage(
        input_tokens=int(getattr(metadata, "prompt_token_count", 0) or 0),
        output_tokens=int(getattr(metadata, "candidates_token_count", 0) or 0) + thoughts,
        reasoning_tokens=thoughts,
        cached_tokens=int(getattr(metadata, "cached_content_token_count", 0) or 0),
    )


class GeminiProvider:
    type = "gemini"

    def __init__(self, spec: ProviderSpec, *, http_client: httpx.AsyncClient | None = None) -> None:
        self.name = spec.name
        # `http_client`: tests pass one with a mock transport. The SDK never retries unless asked to.
        http_options = types.HttpOptions(base_url=spec.base_url, httpx_async_client=http_client)
        self.client = genai.Client(api_key=spec.api_key, http_options=http_options)

    def _parts(self, request: ExtractionRequest) -> list[types.Part]:
        parts: list[types.Part] = []
        for block in user_blocks(request):
            if isinstance(block, ImageBlock):
                parts.append(types.Part.from_bytes(data=block.jpeg, mime_type="image/jpeg"))
            else:
                parts.append(types.Part.from_text(text=block.text))
        return parts

    def config(self, request: ExtractionRequest) -> types.GenerateContentConfig:
        translated = for_gemini(request.schema)
        thinking = None
        if request.reasoning:
            level = "MINIMAL" if request.reasoning in ("none", "minimal") else request.reasoning.upper()
            thinking = types.ThinkingConfig(thinking_level=types.ThinkingLevel(level))
        return types.GenerateContentConfig(
            system_instruction=request.system,
            response_mime_type="application/json",
            response_json_schema=translated.schema,
            max_output_tokens=request.max_output_tokens,
            thinking_config=thinking,
            # No tools are declared; keep the SDK's function-calling loop out of the way.
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            http_options=types.HttpOptions(timeout=int(request.timeout_s * 1000)),
        )

    async def extract(self, request: ExtractionRequest) -> ProviderResult:
        started = time.monotonic()
        try:
            response = await self.client.aio.models.generate_content(
                model=request.model,
                contents=types.Content(role="user", parts=self._parts(request)),
                config=self.config(request),
            )
        except Exception as exc:
            raise map_gemini_error(exc) from exc
        usage = _usage(response.usage_metadata)
        feedback = response.prompt_feedback
        if feedback is not None and feedback.block_reason:
            raise ProviderRefusalError(f"prompt blocked: {feedback.block_reason}", usage=usage)
        candidate = response.candidates[0] if response.candidates else None
        reason = str(getattr(candidate.finish_reason, "name", candidate.finish_reason)) if candidate else None
        if reason in _BLOCKED:
            raise ProviderRefusalError(f"output blocked: {reason}", usage=usage)
        if reason == "MAX_TOKENS":
            raise ProviderOutputTruncatedError("output hit max_output_tokens", usage=usage)
        text = response.text
        if not text:
            raise ProviderOutputTruncatedError(f"no output (finish reason {reason})", usage=usage)
        return ProviderResult(
            json_text=text,
            usage=usage,
            model=response.model_version or request.model,
            latency_ms=elapsed_ms(started),
            strict=True,
        )

    async def ping(self, model: str) -> None:
        try:
            await self.client.aio.models.generate_content(
                model=model,
                contents="Reply with OK.",
                config=types.GenerateContentConfig(max_output_tokens=8, http_options=types.HttpOptions(timeout=20_000)),
            )
        except Exception as exc:
            raise map_gemini_error(exc) from exc

    async def aclose(self) -> None:
        await self.client.aio.aclose()
