"""`llm.yaml` (providers + routes + policy, ARCHITECTURE.md §10.3, D-015) and `pricing.yaml` (§10.3, §10.6).

Both ship inside the package (`llm/llm.yaml`, `llm/pricing.yaml`); `DOCEXTRACT_LLM_ROUTING_FILE` and
`DOCEXTRACT_LLM_PRICING_FILE` replace them. String values may reference environment variables as
`${DOCEXTRACT_NAME}` or `${DOCEXTRACT_NAME:-default}` (only `DOCEXTRACT_*` names, D-002); API keys are
never written in the file, only the name of the variable holding them (`api_key_env`).

Resolution rules (`load_llm_config`):

- a route entry whose provider has no key (or, for `openai_compat`, no `base_url`) is dropped;
- `certified_models_only` (default: true in cloud, false in self-host, D-015) refuses to start with an
  uncertified model in any route;
- an `extract` route left empty falls back to the Fake provider in self-host (D-028: the instance still
  processes documents, with empty results, and doctor warns) and refuses to start in cloud; an empty
  `classify` or `escalate` route disables classification (org default template) or escalation;
- the Fake provider may only be configured explicitly in self-host.

Every entry is also kept in `declared` (whether or not the platform has a key for it): an organization that brings
its own key for a provider type (M10, `llm_credentials`) routes through those entries with its key (`Router.for_org`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from docextract.config import ENV_PREFIX, Settings
from docextract.llm.base import PURPOSES, ProviderSpec, Purpose, Reasoning

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_ROUTING_FILE = PACKAGE_DIR / "llm.yaml"
DEFAULT_PRICING_FILE = PACKAGE_DIR / "pricing.yaml"
FAKE = "fake"

ProviderType = Literal["openai", "anthropic", "gemini", "openai_compat", "fake"]
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class LLMConfigError(ValueError):
    """llm.yaml / pricing.yaml is invalid, or the resolved routes can't run in this deployment."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProviderConfig(_Strict):
    type: ProviderType
    api_key_env: str | None = None
    base_url: str | None = None
    # openai_compat: {"structured_outputs": false} for servers without json_schema support.
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("api_key_env")
    @classmethod
    def _prefixed(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith(ENV_PREFIX):
            raise ValueError(f"must name a {ENV_PREFIX}* environment variable (D-002), got {value!r}")
        return value


class RouteEntry(_Strict):
    provider: str
    model: str = Field(min_length=1)
    reasoning: Reasoning | None = None
    max_output_tokens: int | None = Field(default=None, ge=256, le=128_000)

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"


class Policy(_Strict):
    timeout_s: float = Field(default=60, gt=0, le=600)
    max_fallback_depth: int = Field(default=2, ge=0, le=10)
    per_document_cost_cap_usd: Decimal | None = Field(default=Decimal("0.05"), ge=0)
    max_output_tokens: int = Field(default=16_000, ge=256, le=128_000)


class RoutingFile(_Strict):
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    routes: dict[Purpose, list[RouteEntry]] = Field(default_factory=dict)
    policy: Policy = Field(default_factory=Policy)
    certified_models_only: bool | None = None


class ModelPrice(_Strict):
    """USD per 1M tokens; reasoning tokens are billed as output (§10.3)."""

    input: Decimal = Field(ge=0)
    cached_input: Decimal | None = Field(default=None, ge=0)
    output: Decimal = Field(ge=0)
    certified: bool = False
    eval_report: str | None = None  # the eval run that certified the model (§10.6)


@dataclass(frozen=True)
class Pricing:
    """`pricing.yaml`: {provider instance name: {model id: ModelPrice}}."""

    models: Mapping[str, Mapping[str, ModelPrice]] = field(default_factory=dict)

    def price(self, provider: str, model: str) -> ModelPrice | None:
        return self.models.get(provider, {}).get(model)

    def certified(self, provider: str, model: str) -> bool:
        price = self.price(provider, model)
        return price is not None and price.certified


@dataclass(frozen=True)
class LLMConfig:
    providers: Mapping[str, ProviderSpec]
    routes: Mapping[Purpose, tuple[RouteEntry, ...]]
    policy: Policy
    pricing: Pricing
    certified_models_only: bool
    auto_fake: bool = False  # no provider configured for `extract`: the Fake provider answers (D-028)
    notes: tuple[str, ...] = ()  # dropped entries and disabled routes, for logs and doctor
    # Every entry of llm.yaml's routes, also those the platform has no key for (organizations' own keys, M10).
    declared: Mapping[Purpose, tuple[RouteEntry, ...]] = field(default_factory=dict)

    def route(self, purpose: Purpose) -> tuple[RouteEntry, ...]:
        return self.routes.get(purpose, ())

    def declared_route(self, purpose: Purpose) -> tuple[RouteEntry, ...]:
        return self.declared.get(purpose, ())

    def entries(self) -> list[RouteEntry]:
        """Distinct (provider, model) entries across all routes, in route order."""
        seen: dict[str, RouteEntry] = {}
        for purpose in PURPOSES:
            for entry in self.route(purpose):
                seen.setdefault(entry.label, entry)
        return list(seen.values())


def interpolate(value: Any, environ: Mapping[str, str]) -> Any:
    """Replace `${DOCEXTRACT_X}` / `${DOCEXTRACT_X:-default}` in every string of a parsed YAML tree."""
    if isinstance(value, dict):
        return {key: interpolate(item, environ) for key, item in value.items()}
    if isinstance(value, list):
        return [interpolate(item, environ) for item in value]
    if not isinstance(value, str):
        return value

    def replace(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        if not name.startswith(ENV_PREFIX):
            raise LLMConfigError(f"${{{name}}}: only {ENV_PREFIX}* variables can be interpolated (D-002)")
        resolved = environ.get(name) or default
        if resolved is None:
            raise LLMConfigError(f"${{{name}}} is not set and has no default (use ${{{name}:-default}})")
        return resolved

    return _VARIABLE.sub(replace, value)


def _read_yaml(path: Path, what: str) -> Any:
    try:
        return yaml.safe_load(path.read_text()) or {}
    except OSError as exc:
        raise LLMConfigError(f"cannot read {what} {path}: {exc.strerror or exc}") from None
    except yaml.YAMLError as exc:
        raise LLMConfigError(f"{what} {path} is not valid YAML: {exc}") from None


def _pydantic_problem(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or '(file)'}: {error['msg']}" for error in exc.errors()
    )


def load_pricing(path: Path | None = None) -> Pricing:
    path = path or DEFAULT_PRICING_FILE
    raw = _read_yaml(path, "pricing file")
    if not isinstance(raw, dict):
        raise LLMConfigError(f"pricing file {path} must map provider names to models")
    models: dict[str, dict[str, ModelPrice]] = {}
    for provider, entries in raw.items():
        if not isinstance(entries, dict):
            raise LLMConfigError(f"pricing file {path}: {provider!r} must map model ids to prices")
        models[str(provider)] = {}
        for model, price in entries.items():
            try:
                # YAML floats → strings first so 0.10 stays exactly 0.10, never a binary fraction.
                exact = {k: (str(v) if isinstance(v, float) else v) for k, v in (price or {}).items()}
                models[str(provider)][str(model)] = ModelPrice.model_validate(exact)
            except ValidationError as exc:
                raise LLMConfigError(f"pricing file {path}: {provider}.{model}: {_pydantic_problem(exc)}") from None
    return Pricing(models)


def parse_routing(raw: Any, environ: Mapping[str, str], source: str = "llm.yaml") -> RoutingFile:
    if not isinstance(raw, dict):
        raise LLMConfigError(f"{source} must be a mapping with providers, routes and policy")
    try:
        return RoutingFile.model_validate(interpolate(raw, environ))
    except ValidationError as exc:
        raise LLMConfigError(f"{source}: {_pydantic_problem(exc)}") from None


def resolve(
    routing: RoutingFile,
    pricing: Pricing,
    *,
    environ: Mapping[str, str],
    deployment_mode: str,
    source: str = "llm.yaml",
) -> LLMConfig:
    cloud = deployment_mode == "cloud"
    specs: dict[str, ProviderSpec] = {}
    for name, provider in routing.providers.items():
        if provider.type == FAKE and cloud:
            raise LLMConfigError(f"{source}: provider {name!r} is the Fake provider, which cloud mode refuses")
        api_key = environ.get(provider.api_key_env) if provider.api_key_env else None
        specs[name] = ProviderSpec(
            name=name, type=provider.type, api_key=api_key or None, base_url=provider.base_url, options=provider.options
        )

    certified_only = routing.certified_models_only if routing.certified_models_only is not None else cloud
    notes: list[str] = []
    routes: dict[Purpose, tuple[RouteEntry, ...]] = {}
    declared: dict[Purpose, tuple[RouteEntry, ...]] = {}
    uncertified: list[str] = []
    for purpose in PURPOSES:
        kept: list[RouteEntry] = []
        listed: list[RouteEntry] = []
        for entry in routing.routes.get(purpose, []):
            spec = specs.get(entry.provider)
            if spec is None:
                raise LLMConfigError(f"{source}: routes.{purpose}: unknown provider {entry.provider!r}")
            if not certified_only or pricing.certified(entry.provider, entry.model):
                listed.append(entry)
            if not spec.configured:
                missing = f"{routing.providers[entry.provider].api_key_env or 'base_url'} not set"
                notes.append(f"{purpose}: {entry.label} skipped ({missing})")
                continue
            if certified_only and not pricing.certified(entry.provider, entry.model):
                uncertified.append(f"{purpose}: {entry.label}")
            kept.append(entry)
        routes[purpose] = tuple(kept)
        declared[purpose] = tuple(listed)
    if uncertified:
        raise LLMConfigError(
            "certified_models_only is on and these route entries are not certified in pricing.yaml "
            f"(§10.6): {', '.join(uncertified)}"
        )

    auto_fake = False
    if not routes["extract"]:
        if cloud:
            raise LLMConfigError(
                "no LLM provider is configured for the extract route: set a provider key "
                "(e.g. DOCEXTRACT_OPENAI_API_KEY) or DOCEXTRACT_LLM_ROUTING_FILE"
            )
        auto_fake = True
        specs.setdefault(FAKE, ProviderSpec(name=FAKE, type=FAKE))
        routes["extract"] = (RouteEntry(provider=FAKE, model="fake"),)
        if not routes["classify"]:
            routes["classify"] = (RouteEntry(provider=FAKE, model="fake"),)
        notes.append("extract: no provider configured, using the Fake provider (empty results)")
    disabled_routes: tuple[tuple[Purpose, str], ...] = (
        ("classify", "classification uses the default template"),
        ("escalate", "no escalation"),
    )
    for purpose, disabled in disabled_routes:
        if not routes[purpose]:
            notes.append(f"{purpose}: no provider configured, {disabled}")
    return LLMConfig(
        providers=specs,
        routes=routes,
        policy=routing.policy,
        pricing=pricing,
        certified_models_only=certified_only,
        auto_fake=auto_fake,
        notes=tuple(notes),
        declared=declared,
    )


def load_llm_config(settings: Settings, environ: Mapping[str, str] | None = None) -> LLMConfig:
    environ = os.environ if environ is None else environ
    path = settings.llm_routing_file or DEFAULT_ROUTING_FILE
    routing = parse_routing(_read_yaml(path, "LLM routing file"), environ, source=str(path))
    pricing = load_pricing(settings.llm_pricing_file)
    return resolve(routing, pricing, environ=environ, deployment_mode=settings.deployment_mode, source=str(path))


@dataclass(frozen=True)
class LLMStatus:
    """What the dashboard learns about the LLM setup (never keys or models): whether documents are answered
    by the Fake provider (no provider configured, D-028 — the dashboard shows a banner) and whether the
    `escalate` route exists (a re-run may use it, D-033)."""

    fake: bool
    escalate: bool
    problem: str | None = None
    # The platform's `extract` route as (provider, model), for the public status (§18): empty when an entry needs no
    # provider (the Fake provider is always there).
    extract_entries: tuple[tuple[str, str], ...] = ()


def llm_status(settings: Settings, environ: Mapping[str, str] | None = None) -> LLMStatus:
    try:
        config = load_llm_config(settings, environ)
    except LLMConfigError as exc:  # the worker refuses to start; `docextract doctor` explains
        return LLMStatus(fake=False, escalate=False, problem=str(exc))
    extract = config.route("extract")
    fake = config.auto_fake or any(config.providers[entry.provider].type == FAKE for entry in extract)
    entries = () if fake else tuple((entry.provider, entry.model) for entry in extract)
    return LLMStatus(fake=fake, escalate=bool(config.route("escalate")), extract_entries=entries)


def single_entry(config: LLMConfig, purpose: Purpose, label: str) -> LLMConfig:
    """`docextract eval --model provider:model`: the config with `purpose` routed to that one entry."""
    provider, _, model = label.partition(":")
    if not provider or not model:
        raise LLMConfigError(f"--model must be provider:model (a provider name from llm.yaml), got {label!r}")
    spec = config.providers.get(provider)
    if spec is None and provider == FAKE:
        spec = ProviderSpec(name=FAKE, type=FAKE)
    if spec is None:
        raise LLMConfigError(f"unknown provider {provider!r}; llm.yaml defines: {', '.join(config.providers)}")
    if not spec.configured:
        raise LLMConfigError(f"provider {provider!r} is not configured (its API key or base_url is not set)")
    routes = dict(config.routes)
    entry = RouteEntry(provider=provider, model=model)
    routes[purpose] = (entry,)
    if provider == FAKE:  # offline: the Fake provider also answers the other routes (canned escalations)
        routes = dict.fromkeys(PURPOSES, (entry,))
    return LLMConfig(
        providers={**config.providers, provider: spec},
        routes=routes,
        policy=config.policy,
        pricing=config.pricing,
        certified_models_only=False,
        auto_fake=config.auto_fake and provider == FAKE,
        notes=config.notes,
    )
