"""Dry-run provider: builds the real requests, estimates tokens, sends nothing and returns no items."""

from __future__ import annotations

from types import MappingProxyType

from pileorder.models import ChunkRequest, ProviderResponse, Usage
from pileorder.providers.tokens import estimate_input, estimate_output


class DryRunProvider:
    name = "dry-run"
    capabilities = MappingProxyType({"vision": True, "strict_schema": True, "batch": False})

    async def send(self, request: ChunkRequest) -> ProviderResponse:
        return ProviderResponse(items=(), usage=Usage(estimate_input(request), estimate_output(request)))
