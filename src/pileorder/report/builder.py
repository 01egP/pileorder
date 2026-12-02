"""Collect `ReportData` for a finished sample from the manifest and the run totals."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

from pileorder.export.rows import row
from pileorder.manifest import ManifestStore
from pileorder.models import GroupBy, JobSpec, ReportData, RunMode, RunResult
from pileorder.report.cost import CostEstimator

MAX_TABLE_ROWS = 100


class ReportBuilder:
    def __init__(self, spec: JobSpec, store: ManifestStore) -> None:
        self.spec = spec
        self.store = store
        self.costs = CostEstimator(spec.model.price)

    def build(self, result: RunResult, *, prefix_tokens: int = 0) -> ReportData:
        """`prefix_tokens` — estimated tokens of the shared system prompt + schema sent with every request."""
        rows = []
        review_by_field: Counter[str] = Counter()
        failed_reasons: Counter[str] = Counter()
        total = 0
        for item in self.store.iter_results(run_mode=RunMode.SAMPLE.value):
            total += 1
            if len(rows) < MAX_TABLE_ROWS:
                rows.append(row(item, self.spec))
            review_by_field.update({f["field"] for f in item.check_failures or []})
            if item.status == "failed":
                failed_reasons[item.error or "unknown"] += 1

        cost = self.costs.cost(result.usage)
        processed = result.done + result.failed
        per_unit = self.costs.scale(cost, Decimal(1) / processed) if processed else None
        pending = len(self.store.full_candidates(self.spec.semantic_hash, retry_failed=False, force=False))
        time_s = pending * result.elapsed_s / processed if processed and result.elapsed_s > 0 else None
        share = None
        if prefix_tokens and result.usage.input_tokens:
            share = min(1.0, prefix_tokens * result.requests / result.usage.input_tokens)

        return ReportData(
            job=self.spec.job,
            mode=result.mode,
            model=f"{self.spec.model.provider} / {self.spec.model.name}",
            fields=tuple(f.name for f in self.spec.fields),
            result=result,
            rows=tuple(rows),
            total_rows=total,
            review_by_field=dict(review_by_field),
            failed_reasons=dict(failed_reasons),
            cost=cost,
            cost_per_unit=per_unit,
            price_note=self.costs.note(self.spec.model.name),
            pending_units=pending,
            projected_cost=self.costs.scale(per_unit, pending),
            projected_time_s=time_s,
            prefix_share=share,
            chunk_size=self.spec.batching.chunk_size,
            concurrency=self.spec.batching.concurrency,
            config_text=_read(self.spec),
            files_per_unit=self._files_per_unit(),
        )

    def _files_per_unit(self) -> tuple[float, int] | None:
        if self.spec.input.group_by is GroupBy.NONE:
            return None
        return self.store.files_per_unit(run_mode=RunMode.SAMPLE.value)


def _read(spec: JobSpec) -> str:
    try:
        return spec.config_path.read_text(encoding="utf-8")
    except OSError:
        return ""
