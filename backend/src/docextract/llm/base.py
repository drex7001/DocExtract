"""Provider-neutral LLM types (ARCHITECTURE.md §10.1) and the error taxonomy the router acts on.

Adapters (`llm/providers/`) turn an `ExtractionRequest` into one provider call and return the raw JSON
text; they never retry (SDK retries are off) — retries, fallback, breakers and budgets are the
router's job (§10.4, §10.5). Every provider failure is raised as a `ProviderError` subclass whose
class attributes tell the router what to do:

- `retryable`: retry in the same provider (transient: timeouts, connection errors, 5xx, 429);
- `unavailable`: the provider, not the document, is the problem. Counts as a breaker failure, and a
  route exhausted by such errors re-defers the job instead of failing it (D-015). Auth errors are
  unavailable but not retryable (and alert ops); refusals, invalid requests and schema-invalid
  output are deterministic for the document.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal, Protocol

Purpose = Literal["classify", "extract", "escalate"]
# "none" is the lowest setting of newer OpenAI models (gpt-6 has no "minimal").
Reasoning = Literal["none", "minimal", "low", "medium"]
Detail = Literal["low", "high"]
PURPOSES: tuple[Purpose, ...] = ("classify", "extract", "escalate")


@dataclass(frozen=True)
class PageInput:
    """One page as sent to a model: its text layer (when usable) and/or a JPEG image."""

    number: int
    text: str | None = None
    image: bytes | None = None
    detail: Detail = "high"


@dataclass(frozen=True)
class ExtractionRequest:
    system: str
    prompt: str  # the user-turn instructions that precede the pages
    pages: tuple[PageInput, ...]
    schema: dict[str, Any]  # the portable schema (§10.2); each adapter translates it (schema_translate)
    schema_name: str
    model: str
    purpose: Purpose = "extract"
    reasoning: Reasoning | None = None
    timeout_s: float = 60.0
    max_output_tokens: int = 16_000
    feedback: str | None = None  # repair or escalation message, sent after the pages
    document_sha256: str | None = None  # lets the Fake provider answer canned fixtures


@dataclass(frozen=True)
class Usage:
    """Token counts normalized across providers: `input_tokens` includes cached input,
    `output_tokens` includes reasoning tokens (billed as output, §10.3)."""

    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0


@dataclass(frozen=True)
class ProviderResult:
    json_text: str
    usage: Usage
    model: str
    latency_ms: int
    strict: bool = True  # the provider constrained the output to the schema


class ExtractionProvider(Protocol):
    name: str  # the provider instance name from llm.yaml (`providers:` key)
    type: str  # openai | anthropic | gemini | openai_compat | fake

    async def extract(self, request: ExtractionRequest) -> ProviderResult: ...

    async def ping(self, model: str) -> None:
        """A minimal (≈1 output token) call proving the endpoint, key and model work."""
        ...

    async def aclose(self) -> None: ...


class ProviderError(Exception):
    error_class: ClassVar[str] = "provider_error"
    retryable: ClassVar[bool] = False
    unavailable: ClassVar[bool] = True

    def __init__(self, message: str, *, usage: Usage | None = None, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.usage = usage or Usage()  # tokens billed even though the call failed (refusals, truncation)
        self.status_code = status_code


class ProviderTimeoutError(ProviderError):
    error_class = "timeout"
    retryable = True


class ProviderConnectionError(ProviderError):
    error_class = "connection"
    retryable = True


class ProviderServerError(ProviderError):
    error_class = "server_error"
    retryable = True


class ProviderRateLimitedError(ProviderError):
    error_class = "rate_limited"
    retryable = True


class ProviderAuthError(ProviderError):
    """Bad or revoked key, no access to the model: an ops problem, never retried in place."""

    error_class = "auth"


class ProviderModelUnavailableError(ProviderError):
    """The model doesn't exist (retired, mistyped) or the key can't use it: fix llm.yaml."""

    error_class = "model_unavailable"


class ProviderInvalidRequestError(ProviderError):
    error_class = "invalid_request"
    unavailable = False


class ProviderRefusalError(ProviderError):
    """The model declined, or content policy blocked the request."""

    error_class = "refusal"
    unavailable = False


class ProviderOutputTruncatedError(ProviderError):
    error_class = "output_truncated"
    unavailable = False


class SchemaInvalidOutputError(ProviderError):
    """The output is not JSON matching the template (raised by the router after parsing)."""

    error_class = "schema_invalid"
    unavailable = False

    def __init__(self, message: str, *, problems: list[str] | None = None, usage: Usage | None = None) -> None:
        super().__init__(message, usage=usage)
        self.problems = problems or []


@dataclass
class ProviderSpec:
    """A `providers:` entry of llm.yaml after interpolation."""

    name: str
    type: str
    api_key: str | None = None
    base_url: str | None = None
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def configured(self) -> bool:
        if self.type == "fake":
            return True
        if self.type == "openai_compat":
            return bool(self.base_url)
        return bool(self.api_key)
