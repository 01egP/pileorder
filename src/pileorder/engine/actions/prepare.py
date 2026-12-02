"""Before the call: load what goes to the model and build the request."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from pileorder.engine.paths import path_hint
from pileorder.errors import UnreadableInput
from pileorder.interfaces import InputAdapter
from pileorder.models import ChunkContext, ChunkRequest, TextPart, Unit, UnitPayload


class LoadPayloads:
    """adapter.load per unit, in worker threads (resizing images is CPU-bound), plus the `Path:` line if on.

    A unit that cannot be read any more (deleted or broken since `scan`) fails on its own; the rest go on.
    """

    name = "load"

    def __init__(self, adapter: InputAdapter) -> None:
        self.adapter = adapter

    async def run(self, ctx: ChunkContext) -> None:
        loaded = await asyncio.gather(*(asyncio.to_thread(self._load, u, ctx) for u in ctx.units))
        for unit, payload in zip(ctx.units, loaded, strict=True):
            if isinstance(payload, str):
                ctx.failed[unit.id] = payload
            else:
                ctx.payloads.append(payload)

    def _load(self, unit: Unit, ctx: ChunkContext) -> UnitPayload | str:
        try:
            payload = self.adapter.load(unit, ctx.spec)
        except UnreadableInput as e:
            return f"cannot load: {e.reason}"
        except OSError as e:
            return f"cannot load: {e.strerror or e}"
        hint = path_hint(unit, ctx.spec)
        if hint is not None:
            payload = UnitPayload(payload.unit_id, (TextPart(f"Path: {hint}"), *payload.parts))
        return payload


class BuildRequest:
    """Short ids `u1..uN`, each unit's parts after an "Unit id:" line; the system prompt is shared by all."""

    name = "build_request"

    def __init__(self, system_prompt: str, response_schema: Mapping[str, Any]) -> None:
        self.system_prompt = system_prompt
        self.response_schema = response_schema

    async def run(self, ctx: ChunkContext) -> None:
        if not ctx.payloads:
            return  # nothing could be loaded: no request is sent
        short_ids: dict[str, str] = {}
        payloads: list[UnitPayload] = []
        for n, payload in enumerate(ctx.payloads, start=1):
            short = f"u{n}"
            short_ids[short] = payload.unit_id
            payloads.append(UnitPayload(short, (TextPart(f"Unit id: {short}"), *payload.parts)))
        ctx.request = ChunkRequest(
            chunk_id=ctx.chunk_id,
            short_ids=MappingProxyType(short_ids),
            payloads=tuple(payloads),
            system_prompt=self.system_prompt,
            response_schema=self.response_schema,
        )
        ctx.payloads = []  # the request holds the encoded images now; don't keep two copies
