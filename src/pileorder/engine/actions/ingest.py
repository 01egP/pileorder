"""After the call: map items back to units, validate, check, split token usage."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import replace

from pileorder.engine.paths import path_values
from pileorder.engine.validation import validate_item
from pileorder.interfaces import FieldCheck
from pileorder.models import CheckFailure, ChunkContext, UnitResult, Usage


class MatchItems:
    """`u1..uN` → unit ids. An id returned twice makes that unit invalid; unknown ids are ignored."""

    name = "match"

    async def run(self, ctx: ChunkContext) -> None:
        if ctx.request is None or ctx.response is None or ctx.error:
            return
        short_ids = ctx.request.short_ids
        counts = Counter(item.get("id") for item in ctx.response.items)
        for item in ctx.response.items:
            unit_id = short_ids.get(item.get("id"))  # type: ignore[arg-type]
            if unit_id is None:
                continue
            if counts[item["id"]] > 1:
                ctx.invalid[unit_id] = "returned more than once in the model response"
            else:
                ctx.matched[unit_id] = item
        ctx.missing_ids = [
            unit_id for unit_id in short_ids.values() if unit_id not in ctx.matched and unit_id not in ctx.invalid
        ]


class ValidateSchema:
    """Per item, against the job's fields. An invalid item makes only its unit retry."""

    name = "validate"

    async def run(self, ctx: ChunkContext) -> None:
        for unit_id, item in list(ctx.matched.items()):
            reason = validate_item(item, ctx.spec)
            if reason:
                ctx.invalid[unit_id] = reason
                del ctx.matched[unit_id]


class FillPathFields:
    """Fields taken from the unit's path, filled locally after validation and checked like any other field."""

    name = "path_fields"

    async def run(self, ctx: ChunkContext) -> None:
        if not ctx.spec.path_fields or not ctx.matched:
            return
        units = {u.id: u for u in ctx.units}
        for unit_id, item in list(ctx.matched.items()):
            ctx.matched[unit_id] = {**item, **path_values(units[unit_id], ctx.spec)}


class RunChecks:
    """Field checks → `check_failures`. A failed check does not retry the unit: it is done, needs review."""

    name = "checks"

    def __init__(self, checks: Mapping[str, Sequence[FieldCheck]]) -> None:
        self.checks = checks  # field name -> checks for that field, built once per run

    async def run(self, ctx: ChunkContext) -> None:
        for unit_id, item in ctx.matched.items():
            values = {k: v for k, v in item.items() if k != "id"}
            failures: list[CheckFailure] = []
            for field in ctx.spec.fields:
                for check in self.checks.get(field.name, ()):
                    failure = check.check(field, values.get(field.name))
                    if failure is not None:
                        failures.append(failure)
            ctx.results.append(UnitResult(unit_id, values, tuple(failures)))


class SplitUsage:
    """Tokens of the request split evenly over the units sent; remainders go to the first units."""

    name = "split_usage"

    async def run(self, ctx: ChunkContext) -> None:
        if ctx.request is None or ctx.response is None or not ctx.results:
            return
        sent = list(ctx.request.short_ids.values())
        shares = dict(zip(sent, _split(ctx.response.usage, len(sent)), strict=True))
        ctx.results = [replace(r, usage=shares[r.unit_id]) for r in ctx.results]


def _split(usage: Usage, n: int) -> list[Usage]:
    qi, ri = divmod(usage.input_tokens, n)
    qo, ro = divmod(usage.output_tokens, n)
    return [Usage(qi + (i < ri), qo + (i < ro)) for i in range(n)]
