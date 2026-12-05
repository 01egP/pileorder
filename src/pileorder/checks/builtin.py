"""Built-in checks: required, type / format, enum, limits, regex.

Each returns at most one `CheckFailure` per field. A `null` optional value passes every check; the
`required` check is the only one that looks at missing or empty values.
"""

from __future__ import annotations

import difflib
import math
from datetime import date
from typing import Any

from pileorder.models import CheckFailure, FieldSpec, FieldType


def _empty(value: Any) -> bool:
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return not value
    return value is None


def _strings(value: Any) -> list[str]:
    """The string values a text rule applies to: the value itself, or each list item."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def _is_date(value: Any) -> bool:
    """Exactly YYYY-MM-DD and a real day (`fromisoformat` alone also accepts `20240101` and week dates)."""
    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


class RequiredCheck:
    """A required field must be present and non-empty (an empty string or list is not a value)."""

    name = "required"

    def applies_to(self, field: FieldSpec) -> bool:
        return field.required

    def check(self, field: FieldSpec, value: Any) -> CheckFailure | None:
        return CheckFailure(field.name, value, "required value is empty") if _empty(value) else None


class TypeCheck:
    """Formats the response schema cannot express: a real calendar date, a finite number."""

    name = "type"

    def applies_to(self, field: FieldSpec) -> bool:
        return field.type in (FieldType.DATE, FieldType.NUMBER)

    def check(self, field: FieldSpec, value: Any) -> CheckFailure | None:
        if _empty(value):
            return None
        if field.type is FieldType.DATE:
            if not _is_date(value):
                return CheckFailure(field.name, value, "not a date in YYYY-MM-DD format")
        elif isinstance(value, float) and not math.isfinite(value):
            return CheckFailure(field.name, value, "not a finite number")
        return None


class EnumCheck:
    """The value must be one of the allowed values, after trimming and case-folding.

    The value is never replaced: a miss records the closest allowed value as a suggestion. The escape value
    ("none of these fits") is allowed by the schema but always goes to review.
    """

    name = "enum"

    def applies_to(self, field: FieldSpec) -> bool:
        return field.type is FieldType.ENUM and field.enum is not None

    def check(self, field: FieldSpec, value: Any) -> CheckFailure | None:
        enum = field.enum
        assert enum is not None
        if _empty(value) or not isinstance(value, str):
            return None
        key = value.strip().casefold()
        if key == enum.escape_value.strip().casefold():
            return CheckFailure(field.name, value, "no allowed value fits (escape value)")
        if key in enum.lookup:
            return None
        close = difflib.get_close_matches(key, enum.lookup.keys(), n=1, cutoff=0.6)
        return CheckFailure(
            field.name, value, "not in the list of allowed values", enum.lookup[close[0]] if close else None
        )


class LimitsCheck:
    """`max_words` and `max_length` (for a list: per item), `max_items` for lists."""

    name = "limits"

    def applies_to(self, field: FieldSpec) -> bool:
        return any(x is not None for x in (field.max_words, field.max_items, field.max_length))

    def check(self, field: FieldSpec, value: Any) -> CheckFailure | None:
        if isinstance(value, list) and field.max_items is not None and len(value) > field.max_items:
            return CheckFailure(field.name, value, f"{len(value)} items, at most {field.max_items} allowed")
        for text in _strings(value):
            if field.max_words is not None and (words := len(text.split())) > field.max_words:
                return CheckFailure(field.name, value, f"{words} words, at most {field.max_words} allowed")
            if field.max_length is not None and len(text) > field.max_length:
                return CheckFailure(
                    field.name, value, f"{len(text)} characters, at most {field.max_length} allowed"
                )
        return None


class RegexCheck:
    """The whole value (for a list: each item) must match the field's pattern, compiled once by the compiler."""

    name = "regex"

    def applies_to(self, field: FieldSpec) -> bool:
        return field.pattern is not None

    def check(self, field: FieldSpec, value: Any) -> CheckFailure | None:
        assert field.pattern is not None
        for text in _strings(value):
            if not field.pattern.fullmatch(text):
                return CheckFailure(field.name, value, f"does not match the pattern {field.pattern.pattern}")
        return None
