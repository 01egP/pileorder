"""`Pipeline` facade — the composition root. The CLI calls only this."""

from __future__ import annotations

from pathlib import Path
from types import TracebackType

from pileorder.adapters import ADAPTERS
from pileorder.engine import Scanner
from pileorder.export import EXPORTERS
from pileorder.interfaces import InputAdapter
from pileorder.job import JobCompiler
from pileorder.manifest import ManifestStore
from pileorder.models import JobSpec, ScanReport
from pileorder.providers import PROVIDERS
from pileorder.report import RENDERERS

# The composition root imports every registry, so all planned stubs are known (see `not-included`).
__all__ = ["ADAPTERS", "EXPORTERS", "PROVIDERS", "RENDERERS", "Pipeline"]


class Pipeline:
    def __init__(self, spec: JobSpec, store: ManifestStore, adapter: InputAdapter) -> None:
        self.spec = spec
        self.store = store
        self.adapter = adapter

    @classmethod
    def from_config(cls, config_path: Path) -> Pipeline:
        """Compile the config and pick plugs. Fails fast on config errors, before any work or API call."""
        spec = JobCompiler().compile_file(config_path)
        adapter = ADAPTERS.create(spec.input.adapter)
        PROVIDERS.reject_planned(spec.model.provider)
        for fmt in spec.output.formats:
            EXPORTERS.reject_planned(fmt)
        store = ManifestStore.open(spec.manifest_path)
        return cls(spec, store, adapter)

    def scan(self) -> ScanReport:
        return Scanner(self.adapter, self.store).scan(self.spec.input)

    def status(self) -> dict[str, int]:
        return self.store.stats()

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> Pipeline:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()
