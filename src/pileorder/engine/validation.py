"""Validate one returned item against the fields the model fills, with the same rules as the strict response schema.

Providers with strict structured output almost never break these; the check is here for providers and
responses that do (and for the fake provider's junk). Content rules (enum lists checked locally, word limits,
regex, dates) are checks, not schema: they run later and send a unit to review instead of retrying it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pileorder.models import FieldSpec, FieldType, JobSpec


def validate_item(item: Mapping[str, Any], spec: JobSpec) -> str | None:
    """Reason the item does not match the schema, or None."""
    expected = {"id", *(f.name for f in spec.model_fields)}
    extra = sorted(set(item) - expected)
    if extra:
        return f"schema: unexpected field(s) {', '.join(extra)}"
    for f in spec.model_fields:
        if f.name not in item:
            return f"schema: field '{f.name}' is missing"
        reason = _value_problem(f, item[f.name])
        if reason:
            return f"schema: field '{f.name}' {reason}"
    return None


def _value_problem(f: FieldSpec, value: Any) -> str | None:
    if value is None:
        return "is null but required" if f.required else None
    t = f.type
    if t in (FieldType.STRING, FieldType.DATE):
        return None if isinstance(value, str) else "is not a string"
    if t is FieldType.ENUM:
        if not isinstance(value, str):
            return "is not a string"
        assert f.enum is not None
        if f.enum.in_schema and value not in f.enum.values and value != f.enum.escape_value:
            return f"has value {value!r} outside the allowed list"
        return None
    if t is FieldType.BOOLEAN:
        return None if isinstance(value, bool) else "is not a boolean"
    if t is FieldType.INTEGER:
        return None if isinstance(value, int) and not isinstance(value, bool) else "is not an integer"
    if t is FieldType.NUMBER:
        return None if isinstance(value, int | float) and not isinstance(value, bool) else "is not a number"
    if t is FieldType.LIST_STRING:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return "is not a list of strings"
        return None
    return f"has unsupported type {t.value}"
