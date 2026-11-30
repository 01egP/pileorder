"""Rough token estimates for the dry run. Good enough to size a job before spending money; the sample
report measures the real numbers."""

from __future__ import annotations

import io
import math
from collections.abc import Mapping
from typing import Any

from PIL import Image

from pileorder.models import ChunkRequest, ImagePart, TextPart

CHARS_PER_TOKEN = 4
IMAGE_BASE_TOKENS = 85  # high-detail vision pricing: base + per 512-px tile
IMAGE_TILE_TOKENS = 170
OUTPUT_TOKENS_PER_FIELD = 12


def text_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def image_tokens(part: ImagePart) -> int:
    with Image.open(io.BytesIO(part.data)) as img:
        w, h = img.size
    scale = min(1.0, 2048 / max(w, h))  # fit into 2048 × 2048
    w, h = w * scale, h * scale
    scale = min(1.0, 768 / min(w, h))  # shortest side to 768
    w, h = w * scale, h * scale
    tiles = math.ceil(w / 512) * math.ceil(h / 512)
    return IMAGE_BASE_TOKENS + IMAGE_TILE_TOKENS * tiles


def estimate_input(request: ChunkRequest) -> int:
    total = text_tokens(request.system_prompt) + text_tokens(str(request.response_schema))
    for payload in request.payloads:
        for part in payload.parts:
            total += text_tokens(part.text) if isinstance(part, TextPart) else image_tokens(part)
    return total


def estimate_output(request: ChunkRequest) -> int:
    fields = _item_properties(request.response_schema)
    return len(request.payloads) * max(1, len(fields)) * OUTPUT_TOKENS_PER_FIELD


def _item_properties(schema: Mapping[str, Any]) -> Mapping[str, Any]:
    return schema.get("properties", {}).get("items", {}).get("items", {}).get("properties", {})
