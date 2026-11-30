"""`Pipeline` facade — the composition root. The CLI calls only this."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from types import TracebackType

from pileorder.adapters import ADAPTERS
from pileorder.engine import DEFAULT_SEED, ChunkWorker, Orchestrator, Progress, RetryPolicy, RunPlanner, Scanner
from pileorder.errors import ConfigChanged
from pileorder.export import EXPORTERS
from pileorder.interfaces import InputAdapter, ModelProvider
from pileorder.job import JobCompiler
from pileorder.manifest import ManifestStore
from pileorder.models import JobSpec, RunPlan, RunResult, ScanReport
from pileorder.providers import PROVIDERS, DryRunProvider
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

    def sample(
        self,
        n: int,
        seed: int = DEFAULT_SEED,
        *,
        dry_run: bool = False,
        provider: ModelProvider | None = None,
        on_progress: Callable[[Progress], None] | None = None,
    ) -> RunResult:
        """Run a seeded random subset. Each sample replaces the previous one; config edits need no `--force`."""
        if not dry_run:
            self.store.reset_sample()
        plan = self.planner().sample(n, seed)
        return self._execute(plan, dry_run=dry_run, provider=provider, on_progress=on_progress)

    def run(
        self,
        *,
        retry_failed: bool = False,
        limit: int | None = None,
        force: bool = False,
        dry_run: bool = False,
        provider: ModelProvider | None = None,
        on_progress: Callable[[Progress], None] | None = None,
    ) -> RunResult:
        """Process every pending unit. Sample results made with the same config are kept, not paid twice."""
        config_hash = self.spec.semantic_hash
        stale = self.store.stale_full_count(config_hash)
        if stale and not force:
            raise ConfigChanged(stale)
        if not dry_run:
            self.store.adopt_sample(config_hash)
            self.store.sync_duplicates()
        plan = self.planner().full(config_hash, retry_failed=retry_failed, force=force, limit=limit)
        return self._execute(plan, dry_run=dry_run, provider=provider, on_progress=on_progress)

    def planner(self) -> RunPlanner:
        return RunPlanner(self.store, self.spec.batching)

    def _execute(
        self,
        plan: RunPlan,
        *,
        dry_run: bool,
        provider: ModelProvider | None,
        on_progress: Callable[[Progress], None] | None,
    ) -> RunResult:
        if dry_run:
            provider = DryRunProvider()
        elif provider is None:
            provider = PROVIDERS.create(self.spec.model.provider)
        concurrency = self.spec.batching.concurrency
        orchestrator = Orchestrator(
            self.store,
            ChunkWorker.standard(self.spec, self.adapter, provider, asyncio.Semaphore(concurrency)),
            self.planner(),
            RetryPolicy(self.spec.batching.max_attempts),
            concurrency,
            commit=not dry_run,
            on_progress=on_progress,
        )
        try:
            result = asyncio.run(orchestrator.execute(plan, self.spec.semantic_hash))
        except KeyboardInterrupt:
            if orchestrator.last_result is None:
                raise
            return orchestrator.last_result
        if not dry_run:
            self.store.sync_duplicates()
        return result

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
