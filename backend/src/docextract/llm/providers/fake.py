"""The Fake provider (§10.1): deterministic, offline, free.

It answers, in order of preference:

1. **scripted** replies (tests): per purpose, a queue of `FakeReply` values or `ProviderError`s;
2. **canned** answers for known documents: every `<dir>/<case>/` with a `document.*` and a `fake.json`
   (`{"extract": {...}, "escalate": {...}, "classify": {...}}`) answers for that document's SHA-256
   (`eval/seed/` ships such cases, so the demo and `docextract eval --model fake:seed` work offline).
   A canned answer is fitted to the requested schema — keys the template has are kept, others dropped,
   missing ones null — so one answer per document serves any template, custom ones included (M7);
3. otherwise an **empty** result: every nullable field null (classification: no template).

In self-host without any configured provider it is the automatic `extract` route (D-028); results are
then empty and land in review as `missing_required`.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from docextract import jsonutil
from docextract.llm.base import ExtractionRequest, ProviderError, ProviderResult, Purpose, Usage
from docextract.logs import get_logger

log = get_logger("docextract.llm.fake")

CANNED_FILE = "fake.json"


@dataclass(frozen=True)
class FakeReply:
    data: Any = None  # serialized with jsonutil (Decimals verbatim)
    json_text: str | None = None  # raw text instead of `data` (invalid JSON, truncated output …)
    usage: Usage = field(default_factory=Usage)
    delay_s: float = 0.0
    strict: bool = True


def empty_value(schema: dict[str, Any]) -> Any:
    """The emptiest value the schema allows: null where nullable, else an empty container/zero."""
    types = schema.get("type")
    if "anyOf" in schema or (isinstance(types, list) and "null" in types):
        return None
    if types == "object":
        return {key: empty_value(child) for key, child in schema.get("properties", {}).items()}
    if types == "array":
        return []
    if "enum" in schema:
        return schema["enum"][0]
    return {"string": "", "number": 0, "integer": 0, "boolean": False}.get(str(types))


def _types(schema: dict[str, Any]) -> list[Any]:
    types = schema.get("type")
    return types if isinstance(types, list) else [types]


def fit_to_schema(value: Any, schema: dict[str, Any]) -> Any:
    """`value` reshaped to the schema's objects: known keys kept (recursively), unknown keys dropped,
    missing keys filled with their emptiest value. Scalars are left as they are."""
    types = _types(schema)
    if "object" in types:
        if not isinstance(value, dict):
            return empty_value(schema) if value is not None or "null" not in types else None
        return {
            key: fit_to_schema(value[key], child) if key in value else empty_value(child)
            for key, child in schema.get("properties", {}).items()
        }
    if "array" in types and isinstance(value, list):
        return [fit_to_schema(item, schema.get("items", {})) for item in value]
    return value


def _canned_answers(directory: Path) -> dict[str, dict[str, Any]]:
    answers: dict[str, dict[str, Any]] = {}
    if not directory.is_dir():
        return answers
    for case in sorted(path for path in directory.iterdir() if path.is_dir()):
        canned = case / CANNED_FILE
        documents = sorted(case.glob("document.*"))
        if not canned.is_file() or not documents:
            continue
        digest = hashlib.sha256(documents[0].read_bytes()).hexdigest()
        answers[digest] = jsonutil.loads(canned.read_bytes())
    return answers


class FakeProvider:
    type = "fake"

    def __init__(self, name: str = "fake", *, canned_dir: Path | None = None) -> None:
        self.name = name
        self._canned_dir = canned_dir
        self._canned: dict[str, dict[str, Any]] | None = None
        self.script: dict[Purpose, deque[FakeReply | ProviderError]] = defaultdict(deque)
        self.requests: list[ExtractionRequest] = []

    def queue(self, purpose: Purpose, *replies: FakeReply | ProviderError) -> None:
        self.script[purpose].extend(replies)

    def _canned_answer(self, request: ExtractionRequest) -> Any:
        if request.document_sha256 is None or self._canned_dir is None:
            return None
        if self._canned is None:
            self._canned = _canned_answers(self._canned_dir)
        return self._canned.get(request.document_sha256, {}).get(request.purpose)

    async def extract(self, request: ExtractionRequest) -> ProviderResult:
        self.requests.append(request)
        reply: FakeReply | ProviderError
        if self.script[request.purpose]:
            reply = self.script[request.purpose].popleft()
        else:
            canned = self._canned_answer(request)
            if canned is None and request.purpose == "classify":
                canned = {"template_key": "none", "confidence": 0}
            reply = FakeReply(
                data=fit_to_schema(canned, request.schema) if canned is not None else empty_value(request.schema)
            )
        if isinstance(reply, ProviderError):
            raise reply
        if reply.delay_s:
            await asyncio.sleep(reply.delay_s)
        text = reply.json_text if reply.json_text is not None else jsonutil.dumps_str(reply.data)
        return ProviderResult(json_text=text, usage=reply.usage, model=request.model, latency_ms=0, strict=reply.strict)

    async def ping(self, model: str) -> None:
        return None

    async def aclose(self) -> None:
        return None
