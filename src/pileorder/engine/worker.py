"""ChunkWorker: runs the chunk workflow — an ordered list of small actions sharing one context."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence

from pileorder.engine.actions import (
    BuildRequest,
    CallModel,
    FillPathFields,
    LoadPayloads,
    MatchItems,
    RunChecks,
    SplitUsage,
    ValidateSchema,
)
from pileorder.engine.prompt import build_system_prompt
from pileorder.interfaces import ChunkAction, FieldCheck, InputAdapter, ModelProvider
from pileorder.models import ChunkContext, ChunkOutcome, JobSpec, Unit


class ChunkWorker:
    def __init__(self, spec: JobSpec, actions: Sequence[ChunkAction]) -> None:
        self.spec = spec
        self.actions = tuple(actions)

    @classmethod
    def standard(
        cls,
        spec: JobSpec,
        adapter: InputAdapter,
        provider: ModelProvider,
        limit: asyncio.Semaphore,
        checks: Mapping[str, Sequence[FieldCheck]] | None = None,
    ) -> ChunkWorker:
        """load → build → call → match → validate → path fields → checks → usage."""
        return cls(
            spec,
            [
                LoadPayloads(adapter),
                BuildRequest(build_system_prompt(spec), spec.response_schema),
                CallModel(provider, limit),
                MatchItems(),
                ValidateSchema(),
                FillPathFields(),
                RunChecks(checks or {}),
                SplitUsage(),
            ],
        )

    async def process(self, chunk_id: str, units: Sequence[Unit]) -> ChunkOutcome:
        ctx = ChunkContext(spec=self.spec, units=tuple(units), chunk_id=chunk_id)
        for action in self.actions:
            await action.run(ctx)
        return ctx.outcome(chunk_id)
