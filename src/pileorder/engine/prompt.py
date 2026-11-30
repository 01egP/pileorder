"""The static system prompt: identical for every request of a job, so providers can cache it."""

from __future__ import annotations

import json

from pileorder.models import FieldSpec, FieldType, JobSpec

_RULES = """\
You receive several units. Each unit starts with a line "Unit id: <id>" followed by its content.
Judge every unit on its own: never merge units or copy values between them.
Return exactly one item per unit, with the unit's id in the "id" field, and no items for ids you were not given.
Use null for an optional field you cannot determine. Do not invent values that are not supported by the content."""


def build_system_prompt(spec: JobSpec) -> str:
    sections = [spec.instructions, _RULES, "Fields:\n" + "\n".join(_field_line(f) for f in spec.fields)]
    for f in spec.fields:
        if f.enum is not None and not f.enum.in_schema:
            values = "\n".join(f.enum.values)
            sections.append(f"Allowed values for '{f.name}' (one per line):\n{values}")
    if spec.examples:
        lines = ["Examples:"]
        for e in spec.examples:
            lines.append(f"- Input: {e.input_hint}\n  Output: {json.dumps(dict(e.output), ensure_ascii=False)}")
        sections.append("\n".join(lines))
    return "\n\n".join(s for s in sections if s)


def _field_line(f: FieldSpec) -> str:
    bits = [f.type.value, "required" if f.required else "optional"]
    if f.max_words:
        bits.append(f"at most {f.max_words} words")
    if f.max_items:
        bits.append(f"at most {f.max_items} items")
    if f.max_length:
        bits.append(f"at most {f.max_length} characters")
    if f.type is FieldType.ENUM and f.enum is not None:
        bits.append(f"'{f.enum.escape_value}' if no value fits")
    line = f"- {f.name} ({', '.join(bits)})"
    return f"{line}: {f.description}" if f.description else line
