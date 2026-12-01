"""Dry-run provider: builds the real requests, estimates tokens, sends nothing and returns no items."""

from __future__ import annotations

from collections.abc import Iterable
from types import MappingProxyType

from pileorder.models import ChunkRequest, FieldSpec, ProviderResponse, Usage
from pileorder.providers.tokens import estimate_input, estimate_output


class DryRunProvider:
    name = "dry-run"
    capabilities = MappingProxyType({"vision": True, "strict_schema": True, "batch": False})

    def __init__(self, model: str = "", fields: Iterable[FieldSpec] = ()) -> None:
        self.model = model  # picks the image token scheme; unknown or empty → rough estimate
        self.fields = tuple(fields)  # field limits size the answer

    async def send(self, request: ChunkRequest) -> ProviderResponse:
        usage = Usage(estimate_input(request, self.model), estimate_output(request, self.fields))
        return ProviderResponse(items=(), usage=usage)
