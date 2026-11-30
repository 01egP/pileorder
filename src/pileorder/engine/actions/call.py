"""The model call, under the run's single concurrency limit."""

from __future__ import annotations

import asyncio

from pileorder.errors import ProviderError
from pileorder.interfaces import ModelProvider
from pileorder.models import ChunkContext


class CallModel:
    """provider.send. Transport retries (429, 5xx, timeouts) live in the provider / SDK.

    A transient error that is still failing after those retries, a refusal or unparseable content fails
    this attempt of the whole chunk (`ctx.error`) — the units are retried. A non-transient provider error
    (bad key, unknown model) is raised: every other chunk would fail the same way, so the run stops.
    """

    name = "call_model"

    def __init__(self, provider: ModelProvider, limit: asyncio.Semaphore) -> None:
        self.provider = provider
        self.limit = limit

    async def run(self, ctx: ChunkContext) -> None:
        if ctx.request is None:
            return
        try:
            async with self.limit:
                ctx.response = await self.provider.send(ctx.request)
        except ProviderError as e:
            if not e.transient:
                raise
            ctx.error = f"provider error: {e}"
            return
        ctx.error = ctx.response.problem
