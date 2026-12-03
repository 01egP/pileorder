"""`Pipeline` facade: the composition root. The CLI calls only this."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from types import TracebackType

from pileorder.adapters import ADAPTERS
from pileorder.checks import build_checks
from pileorder.engine import (
    DEFAULT_SEED,
    ChunkWorker,
    Orchestrator,
    Progress,
    RetryPolicy,
    RunPlanner,
    Scanner,
)
from pileorder.engine.prompt import build_system_prompt
from pileorder.env import env_files, load_env_file
from pileorder.errors import ConfigChanged
from pileorder.export import EXPORTERS
from pileorder.export.db import check_db_target
from pileorder.interfaces import InputAdapter, ModelProvider
from pileorder.job import JobCompiler
from pileorder.manifest import ManifestStore
from pileorder.models import JobSpec, Money, RunPlan, RunResult, ScanReport, Usage
from pileorder.providers import PROVIDERS, DryRunProvider, create_provider
from pileorder.providers.tokens import estimate_note, schema_tokens, text_tokens
from pileorder.report import RENDERERS, CostEstimator, ReportBuilder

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
        for env in env_files(spec.config_path.parent, Path.cwd()):
            load_env_file(env)
        adapter = ADAPTERS.create(spec.input.adapter)
        PROVIDERS.reject_planned(spec.model.provider)
        for fmt in spec.output.formats:
            EXPORTERS.reject_planned(fmt)
        store = ManifestStore.open(spec.manifest_path)
        return cls(spec, store, adapter)

    @property
    def costs(self) -> CostEstimator:
        return CostEstimator(self.spec.model.price)

    def scan(self) -> ScanReport:
        report = Scanner(self.adapter, self.store, link_duplicates=not self.spec.uses_path).scan(self.spec.input)
        notes = getattr(self.adapter, "scan_notes", None)  # optional: adapters may add lines to the scan output
        return replace(report, notes=tuple(notes())) if notes is not None else report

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
        self._unlink_if_path_matters()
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
        self._unlink_if_path_matters()
        if not dry_run:
            self.store.adopt_sample(config_hash)
            self.store.sync_duplicates()
        plan = self.planner().full(config_hash, retry_failed=retry_failed, force=force, limit=limit)
        return self._execute(plan, dry_run=dry_run, provider=provider, on_progress=on_progress)

    def _unlink_if_path_matters(self) -> None:
        """Links from a scan made before `path_hint` / `path_fields` were set would share one answer."""
        if self.spec.uses_path:
            self.store.unlink_duplicates()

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
            provider = DryRunProvider(self.spec.model.name, self.spec.model_fields)
        elif provider is None:
            provider = create_provider(self.spec.model)
        concurrency = self.spec.batching.concurrency
        worker = ChunkWorker.standard(
            self.spec, self.adapter, provider, asyncio.Semaphore(concurrency), checks=build_checks(self.spec)
        )
        orchestrator = Orchestrator(
            self.store,
            worker,
            self.planner(),
            RetryPolicy(self.spec.batching.max_attempts),
            concurrency,
            commit=not dry_run,
            on_progress=on_progress,
        )
        try:
            result = asyncio.run(_execute_and_close(orchestrator, plan, self.spec.semantic_hash, provider))
        except KeyboardInterrupt:
            if orchestrator.last_result is None:
                raise
            return self._priced(orchestrator.last_result)
        if dry_run:
            result = replace(result, estimate_note=estimate_note(self.spec.model.name))
        else:
            self.store.sync_duplicates()
        return self._priced(result)

    def _priced(self, result: RunResult) -> RunResult:
        return replace(result, cost=self.costs.cost(result.usage))

    def report(self, result: RunResult) -> Path:
        """Write the sample report (markdown) into the output folder. Returns its path."""
        prompt = build_system_prompt(self.spec)
        prefix = text_tokens(prompt) + schema_tokens(self.spec.response_schema)
        data = ReportBuilder(self.spec, self.store).build(result, prefix_tokens=prefix)
        return RENDERERS.create("md").render(data, self.spec.output.dir)

    def export(self, formats: Sequence[str] | None = None) -> list[Path | str]:
        """Write result files from the manifest. Never calls the model; can be repeated any time."""
        formats = list(dict.fromkeys(formats or self.spec.output.formats))
        exporters = [EXPORTERS.create(f) for f in formats]  # fail on a bad format before writing anything
        if "db" in formats:
            check_db_target(self.spec)  # settings, URL and driver, also before writing anything
        return [e.export(self.store, self.spec) for e in exporters]

    def status(self) -> dict[str, int]:
        return self.store.stats()

    def spent(self) -> tuple[Usage, Money | None]:
        """Tokens and cost of every run so far (retries and replaced samples included)."""
        usage = Usage(*self.store.spent_tokens())
        return usage, self.costs.cost(usage)

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> Pipeline:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()


async def _execute_and_close(
    orchestrator: Orchestrator, plan: RunPlan, config_hash: str, provider: ModelProvider
) -> RunResult:
    """Run the plan and close the provider's connections inside the same event loop."""
    try:
        return await orchestrator.execute(plan, config_hash)
    finally:
        close = getattr(provider, "aclose", None)
        if close is not None:
            await close()
