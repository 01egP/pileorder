"""Sockets the engine owns. Outer modules (adapters, providers, checks, exporters, renderers) plug into these.

The engine imports only this module and `models`; it never imports a concrete plug.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from pileorder.manifest.store import ALL, Selection
from pileorder.models import (
    CheckFailure,
    ChunkContext,
    ChunkRequest,
    FieldSpec,
    InputSpec,
    JobSpec,
    ProviderResponse,
    ReportData,
    ScanEntry,
    SkippedEntry,
    Unit,
    UnitPayload,
)

if TYPE_CHECKING:
    from pileorder.manifest.store import ManifestStore


@runtime_checkable
class InputAdapter(Protocol):
    kind: str

    def scan(self, spec: InputSpec) -> Iterable[ScanEntry | SkippedEntry]:
        """List candidate units cheaply (no hashing). Must be deterministic in order."""
        ...

    def fingerprint(self, entry: ScanEntry) -> str:
        """Content hash of an entry. Raises `UnreadableInput` if the file cannot be read or decoded."""
        ...

    def load(self, unit: Unit, spec: JobSpec) -> UnitPayload:
        """Build what goes to the model. CPU-bound: callers run it in a thread."""
        ...


@runtime_checkable
class ModelProvider(Protocol):
    name: str

    @property
    def capabilities(self) -> Mapping[str, bool]: ...  # vision, strict_schema, batch

    async def send(self, request: ChunkRequest) -> ProviderResponse: ...


@runtime_checkable
class FieldCheck(Protocol):
    name: str

    def applies_to(self, field: FieldSpec) -> bool: ...

    def check(self, field: FieldSpec, value: Any) -> CheckFailure | None: ...


@runtime_checkable
class Exporter(Protocol):
    format: str

    def export(
        self, store: ManifestStore, spec: JobSpec, *, out_dir: Path | None = None, selection: Selection = ALL
    ) -> Path | str:
        """Write the results; return the file written, or a line saying where the rows went.

        `out_dir` replaces `spec.output.dir` (a delivery folder); `selection` limits the units (`export --new`).
        """
        ...


@runtime_checkable
class ReportRenderer(Protocol):
    format: str

    def render(self, data: ReportData, out_dir: Path) -> Path: ...


@runtime_checkable
class ChunkAction(Protocol):
    name: str

    async def run(self, ctx: ChunkContext) -> None:
        """Mutate the context; raise only on a hard failure of the whole chunk."""
        ...
