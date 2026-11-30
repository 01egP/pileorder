"""Field specs → one JSON Schema for strict structured output.

Shape: `{"items": [{"id": "u1", <fields>}]}`. Strict mode needs every key listed in `required` and
`additionalProperties: false`, so optional fields are expressed as nullable instead of omitted.
Limits that strict mode does not enforce reliably (`max_words`, `max_items`, regex) are checked locally.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pileorder.models import FieldSpec, FieldType

_SCALAR = {
    FieldType.STRING: "string",
    FieldType.INTEGER: "integer",
    FieldType.NUMBER: "number",
    FieldType.BOOLEAN: "boolean",
    FieldType.DATE: "string",
}


def field_schema(field: FieldSpec) -> dict[str, Any]:
    schema: dict[str, Any]
    if field.type is FieldType.LIST_STRING:
        schema = {"type": "array", "items": {"type": "string"}}
    elif field.type is FieldType.ENUM:
        assert field.enum is not None
        if field.enum.in_schema:
            values: list[Any] = list(field.enum.values)
            if field.enum.escape_value not in values:
                values.append(field.enum.escape_value)
            schema = {"type": "string", "enum": values}
        else:
            schema = {"type": "string"}
    else:
        schema = {"type": _SCALAR[field.type]}

    description = _description(field)
    if description:
        schema["description"] = description

    if not field.required:
        schema["type"] = [schema["type"], "null"]
        if "enum" in schema:
            schema["enum"] = [*schema["enum"], None]
    return schema


def _description(field: FieldSpec) -> str | None:
    parts = [field.description] if field.description else []
    if field.type is FieldType.DATE:
        parts.append("Date as YYYY-MM-DD.")
    if field.type is FieldType.ENUM and field.enum is not None:
        if field.enum.in_schema:
            parts.append(f"Use '{field.enum.escape_value}' if none of the values fits.")
        else:
            parts.append(
                f"One value from the '{field.name}' list in the instructions, "
                f"or '{field.enum.escape_value}' if none fits."
            )
    return " ".join(parts) or None


def build_response_schema(fields: Iterable[FieldSpec]) -> dict[str, Any]:
    fields = list(fields)
    item_properties: dict[str, Any] = {"id": {"type": "string", "description": "The unit id, e.g. u1."}}
    for f in fields:
        item_properties[f.name] = field_schema(f)
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": item_properties,
                    "required": list(item_properties),
                    "additionalProperties": False,
                },
            }
        },
        "required": ["items"],
        "additionalProperties": False,
    }
