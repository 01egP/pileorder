"""`Pipeline` facade: the composition root. The CLI calls only this."""

from __future__ import annotations

import asyncio
import shutil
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
from pileorder.errors import ConfigChanged, ConfigError, ExportError
from pileorder.export import EXPORTERS
from pileorder.export.db import check_db_target
from pileorder.export.delivery import (
    Delivered,
    deliveries_root,
    folder_name,
    in_final_folder,
    temporary_folder,
    write_removed,
)
from pileorder.interfaces import Exporter, InputAdapter, ModelProvider
from pileorder.job import JobCompiler
from pileorder.job.docs import doc_url
from pileorder.manifest import DeliveryRecord, ManifestStore, RunRecord, Selection
from pileorder.models import EvalSpec, JobSpec, Money, RunPlan, RunResult, ScanReport, Usage
from pileorder.providers import PROVIDERS, DryRunProvider, create_provider
from pileorder.providers.tokens import estimate_note, schema_tokens, text_tokens
from pileorder.report import RENDERERS, CostEstimator, ReportBuilder
from pileorder.report.eval import EvalResult, Evaluator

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

    def eval(
        self, *, gold: Path | None = None, id_column: str | None = None, run_mode: str | None = None
    ) -> EvalResult:
        """Score the results in the manifest against a gold file; write `eval.md` and `eval_mismatches.csv`.

        `gold` / `id_column` override the config's `eval` section, or stand in for it when there is none.
        Calls no API.
        """
        spec = self.spec.eval
        if spec is None:
            if gold is None:
                raise ConfigError(
                    f"no gold file: add an `eval` section to the config or pass --gold\n  See {doc_url('eval')}"
                )
            spec = EvalSpec(gold=gold.resolve())
        if gold is not None:
            spec = replace(spec, gold=gold.resolve())
        if id_column is not None:
            spec = replace(spec, id_column=id_column)
        return Evaluator(self.spec, spec, self.store, self.costs).evaluate(run_mode)

    def export(self, formats: Sequence[str] | None = None) -> list[Path | str]:
        """Write result files from the manifest. Never calls the model; can be repeated any time."""
        _, exporters = self._exporters(formats)
        return [e.export(self.store, self.spec) for e in exporters]

    def deliver(self, formats: Sequence[str] | None = None) -> Delivered | None:
        """`export --new`: what changed since the last delivery, into a new folder. None if nothing changed.

        The units are marked delivered only once every file is written: a failed delivery is simply
        repeated, and a unit is never marked without being in the files.
        """
        names, exporters = self._exporters(formats)
        root = deliveries_root(self.spec)
        written: Path | None = None  # only a folder this call wrote may be removed on failure
        try:
            with self.store.delivery(names) as draft:
                if draft is None:
                    return None
                final = root / folder_name(draft.id, draft.created_at)
                if final.exists():
                    raise ExportError(
                        f"{final} already exists (was the manifest reset?); move it away and export again"
                    )
                outputs = self._write_delivery(final, exporters, Selection(pending=True))
                written = final
            return Delivered(draft.id, final, outputs, draft.units, draft.removed)
        except BaseException:
            if written is not None:
                shutil.rmtree(written)  # written, but the manifest refused the marks: nothing was delivered
            raise

    def redeliver(self, delivery_id: int, formats: Sequence[str] | None = None) -> Delivered:
        """`export --delivery N`: write delivery N's folder again (if it was lost). Changes nothing in the manifest.

        Units sent again in a later delivery, or changed since, belong to that one and are not in the rebuild.
        """
        record = self.store.get_delivery(delivery_id)
        if record is None:
            last = self.store.last_delivery()
            hint = f"the last one is {last.id}" if last else "there are none yet (pileorder export --new)"
            raise ExportError(f"no delivery {delivery_id}: {hint}")
        names, exporters = self._exporters(formats or record.formats)
        final = deliveries_root(self.spec) / folder_name(record.id, record.created_at)
        if final.exists():
            raise ExportError(f"{final} exists; delete it to write delivery {record.id} again")
        outputs = self._write_delivery(final, exporters, Selection(delivery=record.id))
        return Delivered(record.id, final, outputs, record.units, record.removed, rebuilt=True)

    def _write_delivery(self, final: Path, exporters: list[Exporter], selection: Selection) -> tuple[Path | str, ...]:
        tmp = temporary_folder(final)
        try:
            outputs = [e.export(self.store, self.spec, out_dir=tmp, selection=selection) for e in exporters]
            removed = write_removed(self.store, self.spec, tmp, selection)
            if removed is not None:
                outputs.append(removed)
            tmp.rename(final)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return tuple(in_final_folder(o, tmp, final) for o in outputs)

    def _exporters(self, formats: Sequence[str] | None) -> tuple[list[str], list[Exporter]]:
        names = list(dict.fromkeys(formats or self.spec.output.formats))
        exporters = [EXPORTERS.create(f) for f in names]  # fail on a bad format before writing anything
        if "db" in names:
            check_db_target(self.spec)  # settings, URL and driver, also before writing anything
        return names, exporters

    def undelivered(self) -> tuple[int, int]:
        """(results, removed units) waiting for the next `export --new`."""
        return self.store.undelivered()

    def last_delivery(self) -> DeliveryRecord | None:
        return self.store.last_delivery()

    def last_run(self) -> tuple[RunRecord, Money | None] | None:
        """The latest run (sample or full) and its cost, retries included."""
        run = self.store.last_run()
        if run is None:
            return None
        return run, self.costs.cost(Usage(run.input_tokens, run.output_tokens))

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
