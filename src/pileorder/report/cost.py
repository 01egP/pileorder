"""Token usage → money, with the price table's date carried along."""

from __future__ import annotations

from decimal import Decimal

from pileorder.models import Money, Price, Usage

_MILLION = Decimal(1_000_000)


class CostEstimator:
    def __init__(self, price: Price | None) -> None:
        self.price = price

    def cost(self, usage: Usage) -> Money | None:
        """None when the price is unknown: the report says so instead of showing a made-up number."""
        if self.price is None:
            return None
        p = self.price
        amount = Decimal(usage.input_tokens) * p.input_per_1m + Decimal(usage.output_tokens) * p.output_per_1m
        return Money(amount / _MILLION, prices_as_of=p.as_of)

    @staticmethod
    def scale(money: Money | None, factor: float | Decimal) -> Money | None:
        if money is None:
            return None
        return Money(money.amount * Decimal(str(factor)), money.currency, money.prices_as_of)

    def note(self, model: str) -> str:
        p = self.price
        if p is None:
            return f"no price known for model '{model}' — set `model.price` in the config to see costs"
        when = f", as of {p.as_of}" if p.as_of else ""
        return (
            f"{p.input_per_1m} / {p.output_per_1m} USD per 1M input / output tokens ({p.source}{when}); "
            "check the provider's current prices"
        )
