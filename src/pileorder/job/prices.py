"""The packaged price table: model name → `Price`. The job config may override it."""

from __future__ import annotations

import re
from decimal import Decimal
from functools import cache
from importlib import resources
from typing import Any

import yaml

from pileorder.models import Price

_DATE_SUFFIX = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def base_model_name(model: str) -> str:
    """`gpt-6-sol-2026-05-18` -> `gpt-6-sol`: a dated snapshot shares the entry of its base name."""
    return _DATE_SUFFIX.sub("", model)


@cache
def _table() -> dict[str, Any]:
    text = resources.files("pileorder.data").joinpath("prices.yaml").read_text("utf-8")
    return yaml.safe_load(text)


def packaged_price(provider: str, model: str) -> Price | None:
    """Price of `model` from the packaged table, or None if the table does not know it."""
    table = _table()
    models = table.get(provider) or {}
    entry = models.get(model) or models.get(base_model_name(model))
    if entry is None:
        return None
    return Price(
        input_per_1m=Decimal(str(entry["input_per_1m"])),
        output_per_1m=Decimal(str(entry["output_per_1m"])),
        as_of=str(table.get("as_of")) if table.get("as_of") else None,
        source="packaged table",
    )
