"""Provider adapters against mocked HTTP (§10.1): request shape (structured output, images, reasoning,
no retention), usage mapping, exact money, and every error class the router acts on."""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx
import httpx2
import pytest

from docextract import jsonutil
from docextract.config import TEMPLATES_DIR
from docextract.llm.base import (
    ExtractionRequest,
    PageInput,
    ProviderAuthError,
    ProviderConnectionError,
    ProviderError,
    ProviderInvalidRequestError,
    ProviderModelUnavailableError,
    ProviderOutputTruncatedError,
    ProviderRateLimitedError,
    ProviderRefusalError,
    ProviderServerError,
    ProviderSpec,
    ProviderTimeoutError,
)
from docextract.llm.providers.anthropic import TOOL_NAME, AnthropicProvider
from docextract.llm.providers.fake import fit_to_schema
from docextract.llm.providers.gemini import GeminiProvider
from docextract.llm.providers.openai import OpenAIProvider
from docextract.llm.providers.openai_compat import OpenAICompatProvider
from docextract.templates.compiler import compile_schema
from docextract.templates.definition import TemplateDefinition

from . import pipelineutil

INVOICE_SCHEMA = compile_schema(
    TemplateDefinition.model_validate(jsonutil.loads((TEMPLATES_DIR / "builtin" / "invoice.json").read_bytes()))
)
JPEG = b"\xff\xd8\xff\xe0fake-jpeg"


def request(schema: dict[str, Any] | None = None, **overrides: Any) -> ExtractionRequest:
    values: dict[str, Any] = {
        "system": "SYSTEM RULES",
        "prompt": "Extract the data.",
        "pages": (
            PageInput(1, text="Total 12.50", image=JPEG, detail="low"),
            PageInput(2, image=JPEG, detail="high"),
        ),
        "schema": schema or pipelineutil.TOTAL_SCHEMA,
        "schema_name": "extraction",
        "model": "model-x",
        "timeout_s": 30,
        "max_output_tokens": 4000,
    }
    values.update(overrides)
    return ExtractionRequest(**values)


class Recorder:
    """A mock transport handler: records requests, replays queued responses (or raises)."""

    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.requests: list[Any] = []

    def __call__(self, http_request: Any) -> Any:
        self.requests.append(http_request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def body(self, index: int = -1) -> dict[str, Any]:
        return json.loads(self.requests[index].content)  # type: ignore[no-any-return]


def _x2(status: int, body: dict[str, Any] | str) -> httpx2.Response:
    content = body if isinstance(body, str) else json.dumps(body)
    return httpx2.Response(status, content=content.encode(), headers={"content-type": "application/json"})


def _x1(status: int, body: dict[str, Any] | str) -> httpx.Response:
    content = body if isinstance(body, str) else json.dumps(body)
    return httpx.Response(status, content=content.encode(), headers={"content-type": "application/json"})


# ---- OpenAI (Responses API) --------------------------------------------------------------------------


def openai_response(
    text: str, *, status: str = "completed", content: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "status": status,
        "model": "model-x-2026",
        "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "status": "completed",
                "role": "assistant",
                "content": content or [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": 1200,
            "input_tokens_details": {"cached_tokens": 200},
            "output_tokens": 30,
            "output_tokens_details": {"reasoning_tokens": 10},
            "total_tokens": 1230,
        },
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }


def openai_provider(recorder: Recorder) -> OpenAIProvider:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(recorder))
    return OpenAIProvider(ProviderSpec("openai", "openai", api_key="sk-test"), http_client=client)


async def test_openai_request_shape_and_result() -> None:
    recorder = Recorder(_x2(200, openai_response('{"total": 12.50}')))
    result = await openai_provider(recorder).extract(request(reasoning="none"))
    sent = recorder.body()
    assert recorder.requests[0].url.path.endswith("/responses")
    assert recorder.requests[0].headers["authorization"] == "Bearer sk-test"
    assert sent["model"] == "model-x"
    assert sent["instructions"] == "SYSTEM RULES"
    assert sent["store"] is False
    assert sent["reasoning"] == {"effort": "none"}
    assert sent["max_output_tokens"] == 4000
    assert sent["text"]["format"] == {
        "type": "json_schema",
        "name": "extraction",
        "schema": pipelineutil.TOTAL_SCHEMA,
        "strict": True,
    }
    content = sent["input"][0]["content"]
    assert [part["type"] for part in content] == [
        "input_text",
        "input_text",
        "input_image",
        "input_text",
        "input_image",
    ]
    assert "<page_text>\nTotal 12.50\n</page_text>" in content[1]["text"]
    assert content[2]["detail"] == "low"
    assert content[4]["detail"] == "high"
    assert content[2]["image_url"].startswith("data:image/jpeg;base64,")
    assert result.json_text == '{"total": 12.50}'  # raw text: the router parses money as Decimal
    assert (result.usage.input_tokens, result.usage.cached_tokens) == (1200, 200)
    assert (result.usage.output_tokens, result.usage.reasoning_tokens) == (30, 10)
    assert result.model == "model-x-2026"
    assert result.strict


async def test_openai_refusal_and_truncation() -> None:
    refusal = openai_response("", content=[{"type": "refusal", "refusal": "I can't help with that."}])
    with pytest.raises(ProviderRefusalError) as refused:
        await openai_provider(Recorder(_x2(200, refusal))).extract(request())
    assert refused.value.usage.output_tokens == 30  # billed tokens are kept
    with pytest.raises(ProviderOutputTruncatedError):
        await openai_provider(Recorder(_x2(200, openai_response('{"to', status="incomplete")))).extract(request())


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (
            429,
            {"error": {"message": "slow down", "type": "rate_limit", "code": "rate_limit_exceeded"}},
            ProviderRateLimitedError,
        ),
        (
            429,
            {"error": {"message": "no credit", "type": "insufficient_quota", "code": "insufficient_quota"}},
            ProviderAuthError,
        ),
        (
            401,
            {"error": {"message": "bad key", "type": "invalid_request_error", "code": "invalid_api_key"}},
            ProviderAuthError,
        ),
        (403, {"error": {"message": "no access", "type": "permission", "code": None}}, ProviderAuthError),
        (
            404,
            {"error": {"message": "model gone", "type": "invalid_request_error", "code": "model_not_found"}},
            ProviderModelUnavailableError,
        ),
        (
            400,
            {"error": {"message": "flagged", "type": "invalid_request_error", "code": "content_policy_violation"}},
            ProviderRefusalError,
        ),
        (
            400,
            {"error": {"message": "bad schema", "type": "invalid_request_error", "code": None}},
            ProviderInvalidRequestError,
        ),
        (500, {"error": {"message": "boom", "type": "server_error", "code": None}}, ProviderServerError),
        (503, {"error": {"message": "overloaded", "type": "server_error", "code": None}}, ProviderServerError),
    ],
)
async def test_openai_errors(status: int, body: dict[str, Any], expected: type[ProviderError]) -> None:
    with pytest.raises(expected) as raised:
        await openai_provider(Recorder(_x2(status, body))).extract(request())
    assert raised.value.status_code == status


async def test_openai_transport_errors_and_no_sdk_retries() -> None:
    recorder = Recorder(httpx2.ReadTimeout("timed out"))
    with pytest.raises(ProviderTimeoutError):
        await openai_provider(recorder).extract(request())
    assert len(recorder.requests) == 1  # the SDK does not retry: the router does
    with pytest.raises(ProviderConnectionError):
        await openai_provider(Recorder(httpx2.ConnectError("refused"))).extract(request())


async def test_openai_ping() -> None:
    recorder = Recorder(_x2(200, openai_response("OK")))
    await openai_provider(recorder).ping("model-y")
    assert recorder.body()["model"] == "model-y"
    assert recorder.body()["store"] is False


# ---- Anthropic (Messages) ----------------------------------------------------------------------------


def anthropic_message(content: list[dict[str, Any]], stop_reason: str = "end_turn") -> str:
    # Written by hand so the money literal keeps its trailing zero on the wire.
    return json.dumps(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-x",
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": 1000,
                "output_tokens": 50,
                "cache_read_input_tokens": 100,
                "cache_creation_input_tokens": 20,
            },
        }
    ).replace('"TOTAL"', "12.50")


def anthropic_provider(recorder: Recorder) -> AnthropicProvider:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(recorder))
    return AnthropicProvider(ProviderSpec("anthropic", "anthropic", api_key="ak-test"), http_client=client)


async def test_anthropic_strict_json_output_for_small_schemas() -> None:
    recorder = Recorder(_x2(200, anthropic_message([{"type": "text", "text": '{"total": 12.50}'}])))
    result = await anthropic_provider(recorder).extract(request(reasoning="low"))
    sent = recorder.body()
    assert recorder.requests[0].headers["x-api-key"] == "ak-test"
    assert sent["output_config"] == {
        "format": {"type": "json_schema", "schema": pipelineutil.TOTAL_SCHEMA},
        "effort": "low",
    }
    assert "tools" not in sent
    assert sent["system"] == "SYSTEM RULES"
    images = [part for part in sent["messages"][0]["content"] if part["type"] == "image"]
    assert images[0]["source"]["media_type"] == "image/jpeg"
    assert result.strict
    assert result.json_text == '{"total": 12.50}'
    # input = uncached + cache reads + cache writes; cached = cache reads
    assert (result.usage.input_tokens, result.usage.cached_tokens, result.usage.output_tokens) == (1120, 100, 50)


async def test_anthropic_large_schemas_use_a_forced_tool_and_keep_money_exact() -> None:
    body = anthropic_message(
        [{"type": "tool_use", "id": "tu_1", "name": TOOL_NAME, "input": {"total": "TOTAL"}}], "tool_use"
    )
    recorder = Recorder(_x2(200, body))
    result = await anthropic_provider(recorder).extract(request(INVOICE_SCHEMA, reasoning="none"))
    sent = recorder.body()
    assert sent["tool_choice"] == {"type": "tool", "name": TOOL_NAME}
    assert sent["tools"][0]["input_schema"] == INVOICE_SCHEMA
    assert "output_config" not in sent  # no format (not strict) and no effort for "none"
    assert not result.strict
    assert result.json_text == '{"total":12.50}'
    assert jsonutil.loads(result.json_text)["total"] == Decimal("12.50")


async def test_anthropic_stop_reasons() -> None:
    with pytest.raises(ProviderRefusalError):
        await anthropic_provider(Recorder(_x2(200, anthropic_message([], "refusal")))).extract(request())
    with pytest.raises(ProviderOutputTruncatedError):
        await anthropic_provider(Recorder(_x2(200, anthropic_message([], "max_tokens")))).extract(request())
    no_tool = anthropic_message([{"type": "text", "text": "Sorry"}], "end_turn")
    with pytest.raises(ProviderOutputTruncatedError, match="did not call"):
        await anthropic_provider(Recorder(_x2(200, no_tool))).extract(request(INVOICE_SCHEMA))


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (429, ProviderRateLimitedError),
        (401, ProviderAuthError),
        (403, ProviderAuthError),
        (404, ProviderModelUnavailableError),
        (400, ProviderInvalidRequestError),
        (500, ProviderServerError),
        (529, ProviderServerError),
    ],
)
async def test_anthropic_errors(status: int, expected: type[ProviderError]) -> None:
    body = {"type": "error", "error": {"type": "x", "message": "problem"}}
    with pytest.raises(expected):
        await anthropic_provider(Recorder(_x2(status, body))).extract(request())


async def test_anthropic_timeouts() -> None:
    with pytest.raises(ProviderTimeoutError):
        await anthropic_provider(Recorder(httpx2.ReadTimeout("slow"))).extract(request())


# ---- Gemini (google-genai) ---------------------------------------------------------------------------


def gemini_response(text: str, finish: str = "STOP", **extra: Any) -> str:
    return json.dumps(
        {
            "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": finish}],
            "usageMetadata": {
                "promptTokenCount": 900,
                "candidatesTokenCount": 40,
                "thoughtsTokenCount": 5,
                "cachedContentTokenCount": 100,
            },
            "modelVersion": "gemini-x-001",
            **extra,
        }
    )


def gemini_provider(recorder: Callable[[Any], Any]) -> GeminiProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder))
    return GeminiProvider(ProviderSpec("gemini", "gemini", api_key="g-test"), http_client=client)


async def test_gemini_request_shape_and_result() -> None:
    recorder = Recorder(_x1(200, gemini_response('{"total": 12.50}')))
    result = await gemini_provider(recorder).extract(request(reasoning="low"))
    http_request = recorder.requests[0]
    assert http_request.url.path.endswith("/models/model-x:generateContent")
    assert http_request.headers["x-goog-api-key"] == "g-test"
    sent = recorder.body()
    config = sent["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"] == pipelineutil.TOTAL_SCHEMA
    assert config["maxOutputTokens"] == 4000
    thinking = config.get("thinkingConfig") or config.get("thinking_config")
    assert list(thinking.values()) == ["LOW"]
    assert sent["systemInstruction"]["parts"][0]["text"] == "SYSTEM RULES"
    parts = sent["contents"][0]["parts"]
    assert sum("inlineData" in part for part in parts) == 2
    assert result.json_text == '{"total": 12.50}'
    assert (result.usage.input_tokens, result.usage.cached_tokens) == (900, 100)
    assert (result.usage.output_tokens, result.usage.reasoning_tokens) == (45, 5)
    assert result.model == "gemini-x-001"


async def test_gemini_blocked_and_truncated_output() -> None:
    with pytest.raises(ProviderOutputTruncatedError):
        await gemini_provider(Recorder(_x1(200, gemini_response('{"to', "MAX_TOKENS")))).extract(request())
    with pytest.raises(ProviderRefusalError):
        await gemini_provider(Recorder(_x1(200, gemini_response("", "SAFETY")))).extract(request())
    blocked = json.dumps({"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}, "candidates": []})
    with pytest.raises(ProviderRefusalError):
        await gemini_provider(Recorder(_x1(200, blocked))).extract(request())


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (429, ProviderRateLimitedError),
        (403, ProviderAuthError),
        (404, ProviderModelUnavailableError),
        (400, ProviderInvalidRequestError),
        (500, ProviderServerError),
        (504, ProviderTimeoutError),
    ],
)
async def test_gemini_errors(status: int, expected: type[ProviderError]) -> None:
    body = {"error": {"code": status, "message": "problem", "status": "X"}}
    with pytest.raises(expected):
        await gemini_provider(Recorder(_x1(status, body))).extract(request())


async def test_gemini_transport_errors() -> None:
    with pytest.raises(ProviderTimeoutError):
        await gemini_provider(Recorder(httpx.ReadTimeout("slow"))).extract(request())
    with pytest.raises(ProviderConnectionError):
        await gemini_provider(Recorder(httpx.ConnectError("refused"))).extract(request())


# ---- OpenAI-compatible (Chat Completions) ------------------------------------------------------------


def chat_completion(text: str, finish: str = "stop") -> dict[str, Any]:
    return {
        "id": "c1",
        "object": "chat.completion",
        "created": 1,
        "model": "qwen-local",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 700, "completion_tokens": 20, "total_tokens": 720},
    }


def compat_provider(recorder: Recorder, **options: Any) -> OpenAICompatProvider:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(recorder))
    spec = ProviderSpec("local", "openai_compat", base_url="http://vllm.test/v1", options=options)
    return OpenAICompatProvider(spec, http_client=client)


async def test_openai_compatible_json_schema_mode() -> None:
    recorder = Recorder(_x2(200, chat_completion('{"total": 12.50}')))
    result = await compat_provider(recorder).extract(request())
    assert str(recorder.requests[0].url) == "http://vllm.test/v1/chat/completions"
    sent = recorder.body()
    assert sent["response_format"]["type"] == "json_schema"
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert sent["messages"][0] == {"role": "system", "content": "SYSTEM RULES"}
    assert any(part["type"] == "image_url" for part in sent["messages"][1]["content"])
    assert result.strict
    assert (result.usage.input_tokens, result.usage.output_tokens) == (700, 20)


async def test_openai_compatible_json_mode_without_images() -> None:
    recorder = Recorder(_x2(200, chat_completion('{"total": 12.50}')))
    result = await compat_provider(recorder, structured_outputs=False, images=False).extract(request())
    sent = recorder.body()
    assert sent["response_format"] == {"type": "json_object"}
    assert "matches this JSON Schema exactly" in sent["messages"][0]["content"]
    assert all(part["type"] == "text" for part in sent["messages"][1]["content"])
    assert not result.strict
    with pytest.raises(ProviderOutputTruncatedError):
        await compat_provider(Recorder(_x2(200, chat_completion('{"to', "length")))).extract(request())


# ---- Fake provider -----------------------------------------------------------------------------------


def test_fake_canned_answers_fit_any_template_schema() -> None:
    """One canned answer per document serves every template (custom ones in the demo, M7)."""
    schema = {
        "type": "object",
        "properties": {
            "total": {"type": ["number", "null"]},
            "note": {"type": ["string", "null"]},
            "vendor": {
                "type": ["object", "null"],
                "properties": {"name": {"type": ["string", "null"]}, "vat": {"type": ["string", "null"]}},
                "required": ["name", "vat"],
                "additionalProperties": False,
            },
            "lines": {
                "type": ["array", "null"],
                "items": {
                    "type": "object",
                    "properties": {"amount": {"type": ["number", "null"]}},
                    "required": ["amount"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["total", "note", "vendor", "lines"],
        "additionalProperties": False,
    }
    canned = {
        "total": Decimal("12.50"),
        "invoice_number": "INV-1",
        "vendor": {"name": "Acme", "tax_id": "X"},
        "lines": [{"amount": Decimal("12.50"), "description": "Paper"}],
    }
    assert fit_to_schema(canned, schema) == {
        "total": Decimal("12.50"),
        "note": None,
        "vendor": {"name": "Acme", "vat": None},
        "lines": [{"amount": Decimal("12.50")}],
    }
    assert fit_to_schema({"vendor": None}, schema)["vendor"] is None
