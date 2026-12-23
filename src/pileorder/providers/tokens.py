"""Token estimates for the dry run. Good enough to size a job before spending money; the sample report
measures the real numbers.

Images are counted the way OpenAI documents it for each model ("Images and vision" guide, image input
costs, checked 2026-12-01). Requests are sent without `detail`, so the model's `auto` sizing applies:

- patch models: 32-px patches, shrunk to the model's patch budget if it has one, times a model multiplier;
- tile models: base tokens + tile tokens per 512-px tile after fitting 2048 px and a 768-px short side.

Models missing from the guide may have a scheme measured on live runs. A model with neither gets the
most expensive current patch multiplier and the estimate is marked rough.
Reasoning tokens are not estimated: the sample measures them.
"""

from __future__ import annotations

import io
import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from PIL import Image

from pileorder.job.prices import base_model_name
from pileorder.models import ChunkRequest, FieldSpec, FieldType, ImagePart, TextPart

CHARS_PER_TOKEN = 4
PATCH_PX = 32


@dataclass(frozen=True)
class PatchScheme:
    multiplier: float
    max_patches: int | None = None  # patch budget of the `auto` detail level; None: no budget
    max_side: int | None = None  # pixel limit of the `auto` detail level

    def tokens(self, w: int, h: int) -> int:
        if self.max_side and max(w, h) > self.max_side:
            scale = self.max_side / max(w, h)
            w, h = math.floor(w * scale), math.floor(h * scale)
        if self.max_patches and _patches(w, h) > self.max_patches:
            scale = math.sqrt(self.max_patches * PATCH_PX * PATCH_PX / (w * h))
            while _patches(math.floor(w * scale), math.floor(h * scale)) > self.max_patches:
                scale *= 0.999
            w, h = math.floor(w * scale), math.floor(h * scale)
        return math.ceil(_patches(w, h) * self.multiplier)


@dataclass(frozen=True)
class TileScheme:
    base: int
    tile: int

    def tokens(self, w: int, h: int) -> int:
        scale = min(1.0, 2048 / max(w, h))  # fit into 2048 × 2048
        width, height = w * scale, h * scale
        scale = min(1.0, 768 / min(width, height))  # shortest side to 768
        width, height = width * scale, height * scale
        return self.base + self.tile * math.ceil(width / 512) * math.ceil(height / 512)


ImageScheme = PatchScheme | TileScheme

# `auto` sizing per model. Deprecated models are left out: they fall back to the rough scheme.
IMAGE_SCHEMES: Mapping[str, ImageScheme] = {
    "gpt-6-astra": PatchScheme(1.2),
    "gpt-5.6-sol": PatchScheme(1.2),
    "gpt-5.6-terra": PatchScheme(1.2),
    "gpt-5.6-luna": PatchScheme(1.2),
    "gpt-5.5": PatchScheme(1.2, max_patches=10_000, max_side=6000),
    "gpt-5.4": PatchScheme(1.2, max_patches=2500, max_side=2048),
    "gpt-5.4-mini": PatchScheme(1.2, max_patches=2500, max_side=2048),
    "gpt-5.4-nano": PatchScheme(1.2, max_patches=2500, max_side=2048),
    "gpt-5.2": PatchScheme(1.2, max_patches=6144, max_side=2048),
    "gpt-4.1-mini": PatchScheme(1.62, max_patches=6144, max_side=2048),
    "gpt-5.1": TileScheme(70, 140),
    "gpt-4.1": TileScheme(85, 170),
    "gpt-4o": TileScheme(85, 170),
    "gpt-4o-mini": TileScheme(2833, 5667),
}
# Not in the guide: measured on live runs (2026-12-01, 512 / 1024 / 1024 × 768 px images, ~1.55-1.66 per patch).
MEASURED_SCHEMES: Mapping[str, ImageScheme] = {
    "gpt-6-luna": PatchScheme(1.62),
}
ROUGH_SCHEME = PatchScheme(1.62)  # the highest current documented multiplier


def image_scheme(model: str) -> tuple[ImageScheme, str]:
    """The image scheme for `model` and where it comes from: `documented`, `measured` or `rough`."""
    for source, table in (("documented", IMAGE_SCHEMES), ("measured", MEASURED_SCHEMES)):
        scheme = table.get(model) or table.get(base_model_name(model))
        if scheme:
            return scheme, source
    return ROUGH_SCHEME, "rough"


def estimate_note(model: str) -> str:
    _, source = image_scheme(model)
    if source == "documented":
        return f"images counted with the documented {model} scheme; reasoning tokens not included"
    if source == "measured":
        return f"images counted with a scheme measured on {model} runs; reasoning tokens not included"
    return (
        f"rough: no known image scheme for {model}, images counted at x{ROUGH_SCHEME.multiplier} per "
        "32-px patch; reasoning tokens not included. The sample measures the real numbers"
    )


# Text: the pieces the o200k tokenizer splits on: a word with the space before it, digits in groups of three
# (a space before a number is a token of its own), runs of punctuation, line breaks, runs of spaces.
_PIECES = re.compile(r" ?[^\W\d_]+| ?\d+| ?[^\w\s]+|_+|\n|\s+")
WORD_CHARS = 9  # a word costs a token, plus one per this many characters after the first
PUNCT_CHARS = 3  # a run of punctuation (`': {'`) costs a token per this many characters


def text_tokens(text: str) -> int:
    """Close to o200k on the texts pileorder sends (checked 2026-12-02 against tiktoken): invoice text with
    tables of numbers within 2%, prompts, schemas and prose 3-8% over. Characters ÷ 4 was 30-40% under on
    numbers, which a PDF table is full of."""
    n = 0
    for m in _PIECES.finditer(text):
        piece = m.group()
        body = piece.lstrip(" ")
        if not body:  # spaces only
            n += 1 if len(piece) > 1 else 0
        elif body[0].isdigit():
            n += math.ceil(len(body) / 3) + (piece[0] == " ")
        elif body[0].isalpha():
            n += 1 + (len(body) - 1) // WORD_CHARS
        elif body[0] == "\n" or body[0].isspace():
            n += 1
        else:
            n += math.ceil(len(body) / PUNCT_CHARS)
    return n


def schema_tokens(schema: Mapping[str, Any]) -> int:
    """The response schema as the API counts it: compact JSON, about 4 characters a token (o200k on the demo
    schemas; a live invoice run matched it within a few tokens). Text rules overcount JSON punctuation."""
    blob = json.dumps(schema, separators=(",", ":"), ensure_ascii=False, default=dict)
    return math.ceil(len(blob) / CHARS_PER_TOKEN)


def image_tokens(part: ImagePart, scheme: ImageScheme = ROUGH_SCHEME) -> int:
    with Image.open(io.BytesIO(part.data)) as img:
        w, h = img.size
    return scheme.tokens(w, h)


def estimate_input(request: ChunkRequest, model: str = "") -> int:
    scheme, _ = image_scheme(model)
    total = text_tokens(request.system_prompt) + schema_tokens(request.response_schema)
    for payload in request.payloads:
        for part in payload.parts:
            total += text_tokens(part.text) if isinstance(part, TextPart) else image_tokens(part, scheme)
    return total


# Answers stay under the configured limits: assume a typical value fills about this share of the limit.
TYPICAL_SHARE = 0.6
DEFAULT_STRING_TOKENS = 4
DEFAULT_LIST_ITEMS = 3
LIST_ITEM_TOKENS = 2
ID_TOKENS = 2


def estimate_output(request: ChunkRequest, fields: Iterable[FieldSpec] = ()) -> int:
    """Per unit: a JSON object with the id and every field; values sized from the field limits."""
    by_name = {f.name: f for f in fields}
    names = [n for n in _item_properties(request.response_schema) if n != "id"] or list(by_name)
    per_unit = 1 + _key_tokens("id") + ID_TOKENS
    for name in names:
        per_unit += _key_tokens(name) + _value_tokens(by_name.get(name))
    return len(request.payloads) * per_unit


def _key_tokens(name: str) -> int:
    return math.ceil(len(name) / CHARS_PER_TOKEN) + 1  # the name, plus quotes and punctuation


def _value_tokens(field: FieldSpec | None) -> int:
    if field is None:
        return DEFAULT_STRING_TOKENS
    match field.type:
        case FieldType.INTEGER | FieldType.NUMBER:
            return 2
        case FieldType.BOOLEAN:
            return 1
        case FieldType.DATE:
            return 5
        case FieldType.ENUM:
            values = field.enum.values if field.enum else ()
            return text_tokens(max(values, key=len)) + 1 if values else DEFAULT_STRING_TOKENS
        case FieldType.LIST_STRING:
            items = math.ceil(field.max_items * TYPICAL_SHARE) if field.max_items else DEFAULT_LIST_ITEMS
            return 1 + items * LIST_ITEM_TOKENS
    if field.max_words:
        return math.ceil(field.max_words * 1.3 * TYPICAL_SHARE) + 1
    if field.max_length:
        return math.ceil(field.max_length / CHARS_PER_TOKEN * TYPICAL_SHARE) + 1
    return DEFAULT_STRING_TOKENS


def _patches(w: int, h: int) -> int:
    return math.ceil(w / PATCH_PX) * math.ceil(h / PATCH_PX)


def _item_properties(schema: Mapping[str, Any]) -> Mapping[str, Any]:
    return schema.get("properties", {}).get("items", {}).get("items", {}).get("properties", {})
