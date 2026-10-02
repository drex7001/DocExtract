"""The pipeline's decisions, without the database (Appendix C.1 steps 6-11). The worker
(`pipeline/worker.py`) wraps these with claim, storage and persistence; `docextract eval` calls them
directly.

- `classify` (step 6, `template=auto` only): the cheap `classify` route on page 1 picks one of the
  organization's templates — those its `classify_templates` setting allows, each described by its
  `description` (D-035) — or none; confidence below 0.6 counts as none.
- `extract` (steps 7-11): the `extract` route with the template's portable schema; the output must fit
  the template (`conform`) or it is repaired / falls back (router); then normalize, validate, escalate
  when an `error` rule fails (the `escalate` route with the failures stated; the result with fewer
  error failures wins, a tie goes to the escalated one), and decide `completed` / `needs_review`
  under the organization's `review_mode` and the template's review policy.

A route that fails because every provider was unavailable is reported as `unavailable` (the worker
re-defers the job, D-015); one that fails for document-specific reasons is `failed` with
`extraction_failed`, as is running out of budget before any valid result.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from docextract.llm.base import ExtractionRequest
from docextract.llm.router import Budget, CallRecord, OutputRejectedError, Router
from docextract.pipeline.preprocess import Prepared
from docextract.pipeline.prompting import (
    CLASSIFICATION_PROMPT,
    EXTRACTION_PROMPT,
    Candidate,
    classification_system,
    escalation_feedback,
    extraction_system,
)
from docextract.templates.definition import TemplateDefinition
from docextract.templates.validation import ValidationReport, conform, normalize, review_reasons, validate

CLASSIFY_MIN_CONFIDENCE = Decimal("0.6")
NO_TEMPLATE = "none"

ReviewMode = Literal["auto", "always", "never"]
ClassifyFallback = Literal["default_template", "not_a_document"]
Status = Literal["completed", "needs_review", "failed", "unavailable"]


@dataclass(frozen=True)
class ProcessingOptions:
    """The organization's processing settings (`organizations.settings.processing`, Appendix D)."""

    review_mode: ReviewMode = "auto"
    escalation: bool = True
    classify_fallback: ClassifyFallback = "default_template"
    classify_templates: tuple[str, ...] | None = None  # the keys `auto` may pick; None: every template (D-035)

    @classmethod
    def from_settings(cls, settings: dict[str, Any] | None) -> ProcessingOptions:
        processing = (settings or {}).get("processing")
        if not isinstance(processing, dict):
            return cls()
        review_mode = processing.get("review_mode")
        escalation = processing.get("escalation")
        fallback = processing.get("classify_fallback")
        candidates = processing.get("classify_templates")
        return cls(
            review_mode=review_mode if review_mode in ("auto", "always", "never") else "auto",
            escalation=escalation if isinstance(escalation, bool) else True,
            classify_fallback=fallback if fallback in ("default_template", "not_a_document") else "default_template",
            classify_templates=(
                tuple(key for key in candidates if isinstance(key, str)) if isinstance(candidates, list) else None
            ),
        )

    def classifies(self, key: str) -> bool:
        return self.classify_templates is None or key in self.classify_templates


@dataclass(frozen=True)
class TemplateInput:
    key: str
    definition: TemplateDefinition
    schema: dict[str, Any]  # compiled portable schema
    version_id: uuid.UUID | None = None


# ---- Classification ----------------------------------------------------------------------------------


@dataclass
class ClassifyOutcome:
    template_key: str | None  # None: no confident match (the caller applies the fallback)
    confidence: Decimal | None = None
    answered_key: str | None = None
    unavailable: bool = False
    detail: str | None = None
    calls: list[CallRecord] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return {"template_key": self.answered_key, "confidence": self.confidence, "chosen": self.template_key}


def classification_schema(keys: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "template_key": {
                "type": "string",
                "enum": [*keys, NO_TEMPLATE],
                "description": f"Key of the matching template, or {NO_TEMPLATE!r}.",
            },
            "confidence": {"type": "number", "description": "Confidence in the choice, from 0 to 1."},
        },
        "required": ["template_key", "confidence"],
        "additionalProperties": False,
    }


def _accept_classification(keys: set[str]) -> Any:
    def accept(parsed: Any) -> dict[str, Any]:
        if not isinstance(parsed, dict):
            raise OutputRejectedError(["$: expected a JSON object"])
        key, confidence = parsed.get("template_key"), parsed.get("confidence")
        problems = []
        if not isinstance(key, str) or (key not in keys and key.lower() != NO_TEMPLATE):
            problems.append(f"template_key: must be one of {', '.join(sorted(keys))} or {NO_TEMPLATE}")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, Decimal)):
            problems.append("confidence: expected a number from 0 to 1")
        if problems:
            raise OutputRejectedError(problems)
        return {"template_key": key, "confidence": confidence}

    return accept


async def classify(
    router: Router,
    prepared: Prepared,
    candidates: list[Candidate],
    budget: Budget,
    *,
    document_sha256: str | None = None,
) -> ClassifyOutcome:
    if not candidates or not router.has_route("classify"):
        return ClassifyOutcome(None, detail="classification is not configured")
    keys = [candidate.key for candidate in candidates]
    request = ExtractionRequest(
        system=classification_system(candidates),
        prompt=CLASSIFICATION_PROMPT,
        pages=prepared.inputs()[:1],
        schema=classification_schema(keys),
        schema_name="classification",
        model="",
        purpose="classify",
        max_output_tokens=512,
        document_sha256=document_sha256,
    )
    outcome = await router.run("classify", request, _accept_classification(set(keys)), budget)
    if outcome.success is None:
        assert outcome.failure is not None
        return ClassifyOutcome(
            None,
            unavailable=outcome.failure.reason == "unavailable",
            detail=outcome.failure.detail,
            calls=outcome.calls,
        )
    answered = str(outcome.success.data["template_key"])
    try:
        confidence = min(max(Decimal(outcome.success.data["confidence"]), Decimal(0)), Decimal(1))
    except (InvalidOperation, TypeError):
        confidence = Decimal(0)
    chosen = answered if answered in keys and confidence >= CLASSIFY_MIN_CONFIDENCE else None
    return ClassifyOutcome(chosen, confidence, answered, calls=outcome.calls)


# ---- Extraction --------------------------------------------------------------------------------------


@dataclass
class ExtractOutcome:
    status: Status
    reasons: list[str] = field(default_factory=list)
    failure_code: str | None = None
    failure_message: str | None = None
    raw: dict[str, Any] | None = None  # the model output that was kept, as returned
    data: dict[str, Any] | None = None  # normalized
    report: ValidationReport | None = None
    provider: str | None = None
    model: str | None = None
    fallback_depth: int | None = None
    escalated: bool = False
    calls: list[CallRecord] = field(default_factory=list)


def _accept_template(definition: TemplateDefinition) -> Any:
    def accept(parsed: Any) -> dict[str, Any]:
        problems = conform(definition, parsed)
        if problems:
            raise OutputRejectedError(problems)
        assert isinstance(parsed, dict)
        return parsed

    return accept


def decide(
    definition: TemplateDefinition, report: ValidationReport, options: ProcessingOptions
) -> tuple[Status, list[str]]:
    """C.1 step 11 under the org's review mode and the template's review policy."""
    reasons = review_reasons(definition, report)
    if options.review_mode == "never":
        return "completed", []
    if options.review_mode == "always":
        return "needs_review", reasons or ["review_always"]
    return ("needs_review", reasons) if reasons else ("completed", [])


async def extract(
    router: Router,
    prepared: Prepared,
    template: TemplateInput,
    options: ProcessingOptions,
    budget: Budget,
    *,
    document_sha256: str | None = None,
    route: Literal["extract", "escalate"] = "extract",
) -> ExtractOutcome:
    """`route`: `escalate` runs the stronger route directly (a user re-run, D-033); there is then no
    second, escalation call."""
    definition = template.definition
    request = ExtractionRequest(
        system=extraction_system(definition.instructions),
        prompt=EXTRACTION_PROMPT,
        pages=prepared.inputs(),
        schema=template.schema,
        schema_name="extraction",
        model="",
        document_sha256=document_sha256,
    )
    accept = _accept_template(definition)
    outcome = await router.run(route, request, accept, budget)
    calls = list(outcome.calls)
    if outcome.success is None:
        assert outcome.failure is not None
        if outcome.failure.reason == "unavailable":
            return ExtractOutcome("unavailable", failure_message=outcome.failure.detail, calls=calls)
        if outcome.failure.reason == "empty":  # only an organization's own keys can leave a route empty (keys only)
            return ExtractOutcome(
                "failed",
                failure_code="provider_unavailable",
                failure_message=f"No LLM provider can process this document: {outcome.failure.detail}. Add a key in "
                "Settings → LLM keys.",
                calls=calls,
            )
        message = (
            "The LLM cost cap for this document was reached before a valid result."
            if outcome.failure.reason == "budget"
            else "No model returned a usable result for this document."
        )
        return ExtractOutcome("failed", failure_code="extraction_failed", failure_message=message, calls=calls)

    kept = outcome.success
    raw = kept.data
    data = normalize(definition, raw)
    report = validate(definition, data)
    escalated = False
    can_escalate = route == "extract" and options.escalation and router.has_route("escalate")
    if report.errors and can_escalate and not budget.exhausted:
        second = await router.run("escalate", _with_feedback(request, report), accept, budget)
        calls.extend(second.calls)
        if second.success is not None:
            second_data = normalize(definition, second.success.data)
            second_report = validate(definition, second_data)
            if len(second_report.errors) <= len(report.errors):
                kept, raw, data, report, escalated = (
                    second.success,
                    second.success.data,
                    second_data,
                    second_report,
                    True,
                )
    status, reasons = decide(definition, report, options)
    return ExtractOutcome(
        status,
        reasons,
        raw=raw,
        data=data,
        report=report,
        provider=kept.provider,
        model=kept.model,
        fallback_depth=kept.fallback_depth,
        escalated=escalated,
        calls=calls,
    )


def _with_feedback(request: ExtractionRequest, report: ValidationReport) -> ExtractionRequest:
    return replace(request, purpose="escalate", feedback=escalation_feedback(report))
