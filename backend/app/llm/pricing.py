"""Rough cost estimation for agent_runs.est_cost_usd, from list prices. Nebius
prices read from its /models endpoint on 2026-12-30; Gemini as of 2026-09-08.
Models missing here (the intent decision model) count as 0.
"""

from decimal import Decimal

# (input $ / 1M tokens, output $ / 1M tokens)
_PRICES: dict[str, tuple[Decimal, Decimal]] = {
    "deepseek-ai/DeepSeek-V4.1-Flash-1214": (Decimal("0.30"), Decimal("1.20")),
    "thinkingmachines/Inkling-2-Small": (Decimal("0.30"), Decimal("1.00")),
    "openai/gpt-oss-120b": (Decimal("0.15"), Decimal("0.60")),
    "zai-org/GLM-5.4": (Decimal("1.40"), Decimal("4.40")),
    "gemini-3.5-flash-lite": (Decimal("0.30"), Decimal("2.50")),
}

_MILLION = Decimal(1_000_000)


def estimate_cost_usd(model: str, tokens_in: int, tokens_out: int) -> Decimal:
    prices = _PRICES.get(model.partition("@")[0])  # "model@low" costs the same
    if prices is None:
        return Decimal(0)
    price_in, price_out = prices
    return (Decimal(tokens_in) * price_in + Decimal(tokens_out) * price_out) / _MILLION
