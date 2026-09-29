"""llm.yaml + pricing.yaml: interpolation, provider resolution, certification, the Fake auto-route
(D-015, D-028), and the shipped defaults."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from docextract.llm.base import Usage
from docextract.llm.config import (
    DEFAULT_PRICING_FILE,
    LLMConfigError,
    ModelPrice,
    Pricing,
    interpolate,
    load_llm_config,
    load_pricing,
    parse_routing,
    resolve,
    single_entry,
)
from docextract.llm.pricing import call_cost

from .conftest import make_settings

KEYS = {"DOCEXTRACT_OPENAI_API_KEY": "sk-test", "DOCEXTRACT_ANTHROPIC_API_KEY": "ak-test"}

ROUTING = {
    "providers": {
        "openai": {"type": "openai", "api_key_env": "DOCEXTRACT_OPENAI_API_KEY"},
        "anthropic": {"type": "anthropic", "api_key_env": "DOCEXTRACT_ANTHROPIC_API_KEY"},
        "gemini": {"type": "gemini", "api_key_env": "DOCEXTRACT_GEMINI_API_KEY"},
    },
    "routes": {
        "classify": [{"provider": "openai", "model": "cheap-o"}],
        "extract": [
            {"provider": "openai", "model": "${DOCEXTRACT_MODEL_X:-cheap-o}", "reasoning": "none"},
            {"provider": "gemini", "model": "cheap-g"},
            {"provider": "anthropic", "model": "cheap-a"},
        ],
        "escalate": [{"provider": "anthropic", "model": "mid-a", "reasoning": "low"}],
    },
    "policy": {"timeout_s": 30, "max_fallback_depth": 1, "per_document_cost_cap_usd": "0.02"},
}
PRICING = Pricing(
    {
        "openai": {"cheap-o": ModelPrice(input=Decimal("0.10"), cached_input=Decimal("0.01"), output=Decimal("0.50"))},
        "anthropic": {"cheap-a": ModelPrice(input=Decimal(1), output=Decimal(5), certified=True, eval_report="r1")},
    }
)


def _resolve(routing: dict[str, object], environ: dict[str, str], mode: str = "selfhost") -> object:
    return resolve(parse_routing(routing, environ), PRICING, environ=environ, deployment_mode=mode)


def test_interpolation_only_reads_prefixed_variables() -> None:
    assert interpolate({"a": ["${DOCEXTRACT_X:-fallback}", 1]}, {}) == {"a": ["fallback", 1]}
    assert interpolate("${DOCEXTRACT_X:-fallback}", {"DOCEXTRACT_X": "set"}) == "set"
    assert interpolate("${DOCEXTRACT_X:-fallback}", {"DOCEXTRACT_X": ""}) == "fallback"  # empty = unset
    with pytest.raises(LLMConfigError, match="only DOCEXTRACT_"):
        interpolate("${OPENAI_API_KEY}", {"OPENAI_API_KEY": "sk"})
    with pytest.raises(LLMConfigError, match="not set and has no default"):
        interpolate("${DOCEXTRACT_MISSING}", {})


def test_api_key_env_must_be_prefixed() -> None:
    bad = {**ROUTING, "providers": {"openai": {"type": "openai", "api_key_env": "OPENAI_API_KEY"}}}
    with pytest.raises(LLMConfigError, match="DOCEXTRACT_"):
        parse_routing(bad, {})


def test_unknown_keys_and_providers_are_refused() -> None:
    with pytest.raises(LLMConfigError, match="routez"):
        parse_routing({**ROUTING, "routez": {}}, {})
    unknown = {**ROUTING, "routes": {"extract": [{"provider": "mistral", "model": "m"}]}}
    with pytest.raises(LLMConfigError, match="unknown provider 'mistral'"):
        _resolve(unknown, KEYS)


def test_entries_without_a_key_are_dropped_and_the_order_kept() -> None:
    config = _resolve(ROUTING, KEYS)
    assert [entry.label for entry in config.route("extract")] == ["openai:cheap-o", "anthropic:cheap-a"]
    assert any("gemini:cheap-g skipped (DOCEXTRACT_GEMINI_API_KEY not set)" in note for note in config.notes)
    assert config.route("extract")[0].reasoning == "none"
    assert config.policy.per_document_cost_cap_usd == Decimal("0.02")
    assert not config.auto_fake
    assert config.providers["openai"].api_key == "sk-test"


def test_self_host_without_any_key_routes_to_the_fake_provider() -> None:
    config = _resolve(ROUTING, {})
    assert config.auto_fake
    assert [entry.label for entry in config.route("extract")] == ["fake:fake"]
    assert [entry.label for entry in config.route("classify")] == ["fake:fake"]
    assert config.route("escalate") == ()  # no escalation to an empty answer
    assert any("Fake provider" in note for note in config.notes)


def test_cloud_mode_refuses_to_start_without_a_provider_or_with_the_fake_one() -> None:
    with pytest.raises(LLMConfigError, match="no LLM provider is configured"):
        _resolve({**ROUTING, "certified_models_only": False}, {}, "cloud")
    fake = {**ROUTING, "providers": {**ROUTING["providers"], "fake": {"type": "fake"}}}  # type: ignore[dict-item]
    with pytest.raises(LLMConfigError, match="cloud mode refuses"):
        _resolve(fake, KEYS, "cloud")


def test_certified_models_only_defaults_by_mode_and_refuses_uncertified_entries() -> None:
    assert not _resolve(ROUTING, KEYS).certified_models_only  # self-host default
    with pytest.raises(LLMConfigError, match="not certified") as refused:
        _resolve(ROUTING, KEYS, "cloud")  # cloud default: on
    assert "openai:cheap-o" in str(refused.value)
    certified = {
        **ROUTING,
        "routes": {"extract": [{"provider": "anthropic", "model": "cheap-a"}]},
        "certified_models_only": True,
    }
    config = _resolve(certified, KEYS, "cloud")
    assert config.certified_models_only
    assert [entry.label for entry in config.route("extract")] == ["anthropic:cheap-a"]


def test_empty_classify_and_escalate_routes_disable_those_steps() -> None:
    routing = {**ROUTING, "routes": {"extract": [{"provider": "openai", "model": "cheap-o"}]}}
    config = _resolve(routing, KEYS)
    assert config.route("classify") == ()
    assert config.route("escalate") == ()
    assert any("classification uses the default template" in note for note in config.notes)


def test_pricing_is_exact_and_cost_rounds_to_micro_dollars(tmp_path: Path) -> None:
    pricing_file = tmp_path / "pricing.yaml"
    pricing_file.write_text("openai:\n  m: { input: 0.10, cached_input: 0.01, output: 0.50 }\n")
    pricing = load_pricing(pricing_file)
    price = pricing.price("openai", "m")
    assert price is not None
    assert price.input == Decimal("0.10")  # never a binary float
    usage = Usage(input_tokens=12_345, cached_tokens=2_345, output_tokens=1_000, reasoning_tokens=200)
    # 10,000 x 0.10 + 2,345 x 0.01 + 1,000 x 0.50 per million
    assert call_cost(pricing, "openai", "m", usage) == Decimal("0.001523")
    assert call_cost(pricing, "openai", "unpriced", usage) == Decimal("0.000000")
    pricing_file.write_text("openai:\n  m: { input: -1, output: 1 }\n")
    with pytest.raises(LLMConfigError, match=r"openai\.m"):
        load_pricing(pricing_file)


def test_shipped_defaults_load_in_self_host_and_are_all_priced() -> None:
    config = load_llm_config(make_settings(), {"DOCEXTRACT_OPENAI_API_KEY": "sk", "DOCEXTRACT_GEMINI_API_KEY": "g"})
    pricing = load_pricing(DEFAULT_PRICING_FILE)
    assert not config.auto_fake
    for entry in config.entries():
        assert pricing.price(entry.provider, entry.model) is not None, f"{entry.label} has no price"
    for purpose in ("classify", "extract", "escalate"):
        assert all(entry.provider in ("openai", "gemini") for entry in config.route(purpose))
    # The default routes put the cheap tier first and the mid tier on escalation.
    assert config.route("extract")[0].label == "openai:gpt-6-luna"
    assert config.route("escalate")[0].label == "openai:gpt-6-sol"
    # The local OpenAI-compatible provider is defined but unconfigured without a base URL.
    assert not config.providers["local"].configured


def test_shipped_defaults_in_cloud_mode_refuse_uncertified_models() -> None:
    with pytest.raises(LLMConfigError, match="not certified"):
        load_llm_config(make_settings(deployment_mode="cloud"), {"DOCEXTRACT_OPENAI_API_KEY": "sk"})


def test_routing_and_pricing_files_can_be_replaced(tmp_path: Path) -> None:
    routing = tmp_path / "llm.yaml"
    routing.write_text(
        "providers:\n  local: { type: openai_compat, base_url: 'http://vllm:8000/v1' }\n"
        "routes:\n  extract:\n    - { provider: local, model: qwen }\n"
    )
    config = load_llm_config(make_settings(llm_routing_file=routing), {})
    assert [entry.label for entry in config.route("extract")] == ["local:qwen"]
    assert not config.auto_fake
    routing.write_text("routes: [not, a, mapping")
    with pytest.raises(LLMConfigError, match="not valid YAML"):
        load_llm_config(make_settings(llm_routing_file=routing), {})
    with pytest.raises(LLMConfigError, match="cannot read"):
        load_llm_config(make_settings(llm_routing_file=tmp_path / "missing.yaml"), {})


def test_single_entry_for_eval() -> None:
    config = _resolve(ROUTING, KEYS)
    evaluated = single_entry(config, "extract", "anthropic:cheap-a")
    assert [entry.label for entry in evaluated.route("extract")] == ["anthropic:cheap-a"]
    assert [entry.label for entry in evaluated.route("escalate")] == ["anthropic:mid-a"]
    fake = single_entry(config, "extract", "fake:seed")
    assert all([entry.label for entry in fake.route(p)] == ["fake:seed"] for p in ("classify", "extract", "escalate"))
    with pytest.raises(LLMConfigError, match="provider:model"):
        single_entry(config, "extract", "gpt")
    with pytest.raises(LLMConfigError, match="not configured"):
        single_entry(config, "extract", "gemini:cheap-g")
