"""Anthropic adapter: Messages API.

Structured output (D-028): strict `output_config.format` (`json_schema`) when the schema is within
Anthropic's limits (16 union-typed / 24 optional parameters); otherwise a forced call of one tool whose
`input_schema` is the schema, validated by the router afterwards.

The response body is parsed by us with `jsonutil.loads` rather than read from the SDK's objects: a
tool call's `input` would otherwise come back as Python floats, and money must keep its exact digits
(`12.50`).

`reasoning` in llm.yaml maps to `output_config.effort` (models that support effort only).
"""

from __future__ import annotations

import time
from typing import Any

import anthropic
import httpx2

from docextract import jsonutil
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
from docextract.llm.schema_translate import for_anthropic

TOOL_NAME = "record_extraction"
_EFFORT = {"none": None, "minimal": "low", "low": "low", "medium": "medium"}


def map_anthropic_error(exc: Exception) -> ProviderError:
    if isinstance(exc, anthropic.APITimeoutError):
        return ProviderTimeoutError(str(exc))
    if isinstance(exc, anthropic.APIConnectionError):
        return ProviderConnectionError(str(exc))
    if isinstance(exc, anthropic.APIStatusError):
        status = exc.status_code
        message = f"{status}: {exc.message}"
        if status == 429:
            return ProviderRateLimitedError(message, status_code=status)
        if status in (401, 403):
            return ProviderAuthError(message, status_code=status)
        if status == 404:
            return ProviderModelUnavailableError(message, status_code=status)
        if status == 408:
            return ProviderTimeoutError(message, status_code=status)
        if status >= 500:  # includes 529 overloaded
            return ProviderServerError(message, status_code=status)
        return ProviderInvalidRequestError(message, status_code=status)
    if isinstance(exc, httpx2.TimeoutException):
        return ProviderTimeoutError(str(exc))
    if isinstance(exc, httpx2.TransportError):
        return ProviderConnectionError(str(exc))
    return ProviderError(f"{type(exc).__name__}: {exc}")


def _usage(body: dict[str, Any]) -> Usage:
    usage = body.get("usage") or {}
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_write = int(usage.get("cache_creation_input_tokens") or 0)
    return Usage(
        input_tokens=int(usage.get("input_tokens") or 0) + cache_read + cache_write,
        output_tokens=int(usage.get("output_tokens") or 0),
        cached_tokens=cache_read,
    )


class AnthropicProvider:
    type = "anthropic"

    def __init__(self, spec: ProviderSpec, *, http_client: httpx2.AsyncClient | None = None) -> None:
        self.name = spec.name
        self.client = anthropic.AsyncAnthropic(
            api_key=spec.api_key, base_url=spec.base_url, max_retries=0, http_client=http_client
        )

    def _content(self, request: ExtractionRequest) -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = []
        for block in user_blocks(request):
            if isinstance(block, ImageBlock):
                content.append(
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": block.base64}}
                )
            else:
                content.append({"type": "text", "text": block.text})
        return content

    def build(self, request: ExtractionRequest) -> tuple[dict[str, Any], bool]:
        """The Messages API request body (without the model's JSON) and whether it is strict."""
        translated = for_anthropic(request.schema)
        output_config: dict[str, Any] = {}
        body: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_output_tokens,
            "system": request.system,
            "messages": [{"role": "user", "content": self._content(request)}],
        }
        if translated.mode == "json_schema":
            output_config["format"] = {"type": "json_schema", "schema": translated.schema}
        else:
            body["tools"] = [
                {
                    "name": TOOL_NAME,
                    "description": "Record the data extracted from the document.",
                    "input_schema": translated.schema,
                }
            ]
            body["tool_choice"] = {"type": "tool", "name": TOOL_NAME}
        if request.reasoning and _EFFORT[request.reasoning]:
            output_config["effort"] = _EFFORT[request.reasoning]
        if output_config:
            body["output_config"] = output_config
        return body, translated.strict

    async def extract(self, request: ExtractionRequest) -> ProviderResult:
        body, strict = self.build(request)
        started = time.monotonic()
        try:
            raw = await self.client.messages.with_raw_response.create(**body, timeout=request.timeout_s)
            payload: dict[str, Any] = jsonutil.loads(await raw.read())
        except Exception as exc:
            raise map_anthropic_error(exc) from exc
        usage = _usage(payload)
        stop_reason = payload.get("stop_reason")
        if stop_reason == "refusal":
            raise ProviderRefusalError("model refused", usage=usage)
        if stop_reason == "max_tokens":
            raise ProviderOutputTruncatedError("output hit max_tokens", usage=usage)
        blocks = payload.get("content") or []
        if strict:
            text = "".join(block.get("text", "") for block in blocks if block.get("type") == "text")
        else:
            tool_inputs = [block.get("input") for block in blocks if block.get("type") == "tool_use"]
            if not tool_inputs:
                raise ProviderOutputTruncatedError("the model did not call the extraction tool", usage=usage)
            text = jsonutil.dumps_str(tool_inputs[0])
        return ProviderResult(
            json_text=text,
            usage=usage,
            model=str(payload.get("model") or request.model),
            latency_ms=elapsed_ms(started),
            strict=strict,
        )

    async def ping(self, model: str) -> None:
        try:
            await self.client.messages.create(
                model=model, max_tokens=1, messages=[{"role": "user", "content": "Reply with OK."}], timeout=20
            )
        except Exception as exc:
            raise map_anthropic_error(exc) from exc

    async def aclose(self) -> None:
        await self.client.close()
