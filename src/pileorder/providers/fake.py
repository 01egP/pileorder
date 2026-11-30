"""Fake provider: valid answers made up from the response schema, plus scripted failures.

Used by the tests and for trying the tool without an API key (`model.provider: fake`). Script entries are
consumed one per request, in order; after the script runs out every request succeeds.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Iterable, Mapping
from types import MappingProxyType
from typing import Any, Literal

from pileorder.errors import ProviderError
from pileorder.models import ChunkRequest, ProviderResponse, Usage

Behaviour = Literal[
    "ok",
    "drop_last",  # the last unit is missing from the answer
    "duplicate_first",  # the first unit is answered twice
    "unknown_id",  # an extra item with an id that was never sent
    "wrong_type",  # the first unit's first field has the wrong type
    "invalid_json",  # the content cannot be parsed
    "empty",  # empty content
    "refusal",  # the model refuses
    "rate_limit",  # 429 still failing after the SDK's own retries (transient)
    "auth_error",  # bad key: not transient, stops the run
]

INPUT_TOKENS_PER_UNIT = 100
OUTPUT_TOKENS_PER_UNIT = 20


class FakeProvider:
    name = "fake"
    capabilities = MappingProxyType({"vision": True, "strict_schema": True, "batch": False})

    def __init__(
        self,
        script: Iterable[Behaviour] = (),
        *,
        poison: Collection[str] = (),
        latency_s: float = 0.0,
        crash_on_call: int | None = None,
    ) -> None:
        """`poison` — unit ids that make every request containing them fail (refusal).
        `crash_on_call` — raise `RuntimeError` on that call number (1-based), to simulate a killed process."""
        self._script = list(script)
        self.poison = set(poison)
        self.latency_s = latency_s
        self.crash_on_call = crash_on_call
        self.calls: list[tuple[str, ...]] = []  # unit ids of each request, in call order
        self.max_in_flight = 0
        self._in_flight = 0

    async def send(self, request: ChunkRequest) -> ProviderResponse:
        unit_ids = tuple(request.short_ids.values())
        self.calls.append(unit_ids)
        if self.crash_on_call is not None and len(self.calls) == self.crash_on_call:
            raise RuntimeError("simulated crash")
        self._in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self._in_flight)
        try:
            if self.latency_s:
                await asyncio.sleep(self.latency_s)
            else:
                await asyncio.sleep(0)
        finally:
            self._in_flight -= 1

        behaviour: Behaviour = self._script.pop(0) if self._script else "ok"
        if self.poison & set(unit_ids):
            behaviour = "refusal"
        n = len(unit_ids)
        usage = Usage(INPUT_TOKENS_PER_UNIT * n, OUTPUT_TOKENS_PER_UNIT * n)
        if behaviour == "rate_limit":
            raise ProviderError("rate limit (429) after retries", transient=True)
        if behaviour == "auth_error":
            raise ProviderError("invalid API key", transient=False)
        if behaviour == "refusal":
            return ProviderResponse((), usage, finish_reason="stop", refusal="I can't help with that.")
        if behaviour == "invalid_json":
            return ProviderResponse((), usage, error="response is not valid JSON")
        if behaviour == "empty":
            return ProviderResponse((), usage, error="empty response")

        properties = _item_properties(request.response_schema)
        items = [{"id": short, **fake_values(properties, short)} for short in request.short_ids]
        if behaviour == "drop_last":
            items.pop()
        elif behaviour == "duplicate_first":
            items.append(dict(items[0]))
        elif behaviour == "unknown_id":
            items.append({**items[0], "id": f"u{n + 1}"})
        elif behaviour == "wrong_type":
            first_field = next(k for k in properties if k != "id")
            items[0][first_field] = {"not": "valid"}
        return ProviderResponse(tuple(items), usage, finish_reason="stop")


def fake_values(properties: Mapping[str, Any], short_id: str) -> dict[str, Any]:
    """A value of the right type for every field, from the item schema."""
    return {name: _value(schema, name, short_id) for name, schema in properties.items() if name != "id"}


def _value(schema: Mapping[str, Any], name: str, short_id: str) -> Any:
    if "enum" in schema:
        return next(v for v in schema["enum"] if v is not None)
    types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    t = next(t for t in types if t != "null")
    if t == "string":
        if "YYYY-MM-DD" in schema.get("description", ""):
            return "2024-01-01"
        return f"{name} {short_id}"
    if t == "integer":
        return 1
    if t == "number":
        return 1.5
    if t == "boolean":
        return True
    if t == "array":
        return [f"{name} {short_id}"]
    raise ValueError(f"unsupported schema type {t}")


def _item_properties(schema: Mapping[str, Any]) -> Mapping[str, Any]:
    return schema["properties"]["items"]["items"]["properties"]
