"""OpenAI adapter: Responses API with Structured Outputs (strict `json_schema`), `store=False`.

The error mapping is shared with the OpenAI-compatible adapter (same SDK)."""

from __future__ import annotations

import time
from typing import Any

import httpx2
import openai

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
from docextract.llm.schema_translate import for_openai

_POLICY_CODES = frozenset({"content_policy_violation", "content_filter", "invalid_prompt"})
_QUOTA_CODES = frozenset({"insufficient_quota", "billing_hard_limit_reached"})


def map_openai_error(exc: Exception) -> ProviderError:
    """openai SDK exception → provider error taxonomy (§10.4)."""
    if isinstance(exc, openai.APITimeoutError):
        return ProviderTimeoutError(str(exc))
    if isinstance(exc, openai.APIConnectionError):
        return ProviderConnectionError(str(exc))
    if isinstance(exc, openai.APIStatusError):
        status = exc.status_code
        code = getattr(exc, "code", None)
        message = f"{status}: {exc.message}"
        if status == 429:
            if code in _QUOTA_CODES:  # out of credit: not transient, an ops problem
                return ProviderAuthError(message, status_code=status)
            return ProviderRateLimitedError(message, status_code=status)
        if status in (401, 403):
            return ProviderAuthError(message, status_code=status)
        if status == 404:
            return ProviderModelUnavailableError(message, status_code=status)
        if status == 408:
            return ProviderTimeoutError(message, status_code=status)
        if status >= 500:
            return ProviderServerError(message, status_code=status)
        if code in _POLICY_CODES:
            return ProviderRefusalError(message, status_code=status)
        return ProviderInvalidRequestError(message, status_code=status)
    if isinstance(exc, httpx2.TimeoutException):
        return ProviderTimeoutError(str(exc))
    if isinstance(exc, httpx2.TransportError):
        return ProviderConnectionError(str(exc))
    return ProviderError(f"{type(exc).__name__}: {exc}")


def _usage(usage: Any) -> Usage:
    if usage is None:
        return Usage()
    input_details = getattr(usage, "input_tokens_details", None)
    output_details = getattr(usage, "output_tokens_details", None)
    return Usage(
        input_tokens=usage.input_tokens or 0,
        output_tokens=usage.output_tokens or 0,
        reasoning_tokens=(getattr(output_details, "reasoning_tokens", 0) or 0) if output_details else 0,
        cached_tokens=(getattr(input_details, "cached_tokens", 0) or 0) if input_details else 0,
    )


class OpenAIProvider:
    type = "openai"

    def __init__(self, spec: ProviderSpec, *, http_client: httpx2.AsyncClient | None = None) -> None:
        self.name = spec.name
        self.client = openai.AsyncOpenAI(
            api_key=spec.api_key,
            base_url=spec.base_url,
            organization=spec.options.get("organization"),
            max_retries=0,  # the router retries
            http_client=http_client,
        )

    def _content(self, request: ExtractionRequest) -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = []
        for block in user_blocks(request):
            if isinstance(block, ImageBlock):
                content.append({"type": "input_image", "image_url": block.data_uri, "detail": block.detail})
            else:
                content.append({"type": "input_text", "text": block.text})
        return content

    async def extract(self, request: ExtractionRequest) -> ProviderResult:
        translated = for_openai(request.schema)
        kwargs: dict[str, Any] = {
            "model": request.model,
            "instructions": request.system,
            "input": [{"role": "user", "content": self._content(request)}],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": request.schema_name,
                    "schema": translated.schema,
                    "strict": True,
                }
            },
            "max_output_tokens": request.max_output_tokens,
            "store": False,  # no retention of customer documents beyond the call (§17)
            "timeout": request.timeout_s,
        }
        if request.reasoning:
            kwargs["reasoning"] = {"effort": request.reasoning}
        started = time.monotonic()
        try:
            response = await self.client.responses.create(**kwargs)
        except Exception as exc:
            raise map_openai_error(exc) from exc
        usage = _usage(response.usage)
        for item in response.output or []:
            for part in getattr(item, "content", None) or []:
                if getattr(part, "type", None) == "refusal":
                    raise ProviderRefusalError(f"model refused: {part.refusal}", usage=usage)
        if response.status == "incomplete":
            reason = getattr(response.incomplete_details, "reason", None)
            if reason == "content_filter":
                raise ProviderRefusalError("output blocked by the content filter", usage=usage)
            raise ProviderOutputTruncatedError(f"output incomplete ({reason})", usage=usage)
        return ProviderResult(
            json_text=response.output_text,
            usage=usage,
            model=response.model,
            latency_ms=elapsed_ms(started),
            strict=translated.strict,
        )

    async def ping(self, model: str) -> None:
        try:
            await self.client.responses.create(
                model=model, input="Reply with OK.", max_output_tokens=16, store=False, timeout=20
            )
        except Exception as exc:
            raise map_openai_error(exc) from exc

    async def aclose(self) -> None:
        await self.client.close()
