"""LLM call cost from `pricing.yaml` (USD per 1M tokens, §10.3). Exact `Decimal` arithmetic, rounded to
the `llm_calls.cost_usd` scale (numeric(12,6))."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from docextract.llm.base import Usage
from docextract.llm.config import Pricing

COST_QUANTUM = Decimal("0.000001")
_PER_TOKEN = Decimal(1_000_000)


def call_cost(pricing: Pricing, provider: str, model: str, usage: Usage) -> Decimal:
    """Cost of one call; 0 for models without a price (local models, the Fake provider)."""
    price = pricing.price(provider, model)
    if price is None:
        return Decimal(0).quantize(COST_QUANTUM)
    cached = min(usage.cached_tokens, usage.input_tokens)
    cached_rate = price.cached_input if price.cached_input is not None else price.input
    total = (
        Decimal(usage.input_tokens - cached) * price.input
        + Decimal(cached) * cached_rate
        + Decimal(usage.output_tokens) * price.output
    ) / _PER_TOKEN
    return total.quantize(COST_QUANTUM, rounding=ROUND_HALF_UP)
