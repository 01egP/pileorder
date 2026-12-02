"""The static system prompt: identical for every request of a job, so providers can cache it."""

from __future__ import annotations

import json

from pileorder.models import FieldSpec, FieldType, GroupBy, JobSpec, PathHint

_RULES = """\
You receive several units. Each unit starts with a line "Unit id: <id>" followed by its content.
Judge every unit on its own: never merge units or copy values between them.
Return exactly one item per unit, with the unit's id in the "id" field, and no items for ids you were not given.
Use null for an optional field you cannot determine. Do not invent values that are not supported by the content."""

_GROUP_RULE = """\
A unit may contain several photos. All photos of one unit show the same single item from different angles:
combine what they show into one answer for that item."""

_PATH_RULE = """\
A unit may start with a line "Path: ..." — where its file lies in the client's folders.
Treat it as a hint only: when {content} it, trust {trust}."""


_PDF_RULE = """\
A unit may be a document of several pages, or a part of a longer document (its pages are numbered as in the whole
document). Each page starts with a line "Page N:" followed by the page's text or an image of the page.
Read all pages of the unit together for one answer."""


_ROW_RULE = """\
A unit is one spreadsheet row: lines "column: value" (empty cells are left out)."""

_ROW_IMAGE_RULE = """\
A row may be followed by an image of the item, linked from the row: use the image together with the text."""


def build_system_prompt(spec: JobSpec) -> str:
    fields = spec.model_fields
    sections = [spec.instructions, _RULES]
    if spec.input.group_by is not GroupBy.NONE:
        sections.append(_GROUP_RULE)
    if spec.input.path_hint is not PathHint.NONE:
        if spec.input.pdf is not None:
            sections.append(_PATH_RULE.format(content="the document contradicts", trust="the document"))
        else:
            sections.append(_PATH_RULE.format(content="the photos contradict", trust="the photos"))
    if spec.input.pdf is not None:
        sections.append(_PDF_RULE)
    if spec.input.csv is not None:
        sections.append(_ROW_RULE)
        if spec.input.csv.image_url_column:
            sections.append(_ROW_IMAGE_RULE)
    sections.append("Fields:\n" + "\n".join(_field_line(f) for f in fields))
    for f in fields:
        if f.enum is not None and not f.enum.in_schema:
            values = "\n".join(f.enum.values)
            sections.append(f"Allowed values for '{f.name}' (one per line):\n{values}")
    if spec.examples:
        lines = ["Examples:"]
        names = {f.name for f in fields}
        for e in spec.examples:
            output = {k: v for k, v in e.output.items() if k in names}  # path fields are not the model's job
            lines.append(f"- Input: {e.input_hint}\n  Output: {json.dumps(output, ensure_ascii=False)}")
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
