"""Plans, run totals and scan reports — plain data that can print itself."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any

from pileorder.models.chunk import Usage


class RunMode(str, Enum):
    SAMPLE = "sample"
    FULL = "full"


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str = "USD"
    prices_as_of: str | None = None

    def __str__(self) -> str:
        return f"{self.amount:.4f} {self.currency}"


@dataclass(frozen=True)
class ScanReport:
    total: int = 0
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    skipped: int = 0
    missing: int = 0
    duplicates: int = 0
    skipped_reasons: Mapping[str, int] = field(default_factory=dict)
    files: int = 0  # files inside the units found (more than `total` when photos are grouped)
    dropped_files: Mapping[str, int] = field(default_factory=dict)  # reason -> files left out of their unit
    dropped_examples: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # reason -> a few "unit: file"
    notes: tuple[str, ...] = ()  # adapter-specific lines (e.g. PDF documents split into several units)

    def summary(self) -> str:
        found = f"Found {self.total} units"
        if self.files > self.total:
            found += f" ({self.files} files)"
        lines = [
            f"{found}: {self.new} new, {self.changed} changed, {self.unchanged} unchanged.",
            f"Skipped: {self.skipped}. Gone since last scan: {self.missing}. Duplicates (processed once): "
            f"{self.duplicates}.",
        ]
        for reason, count in sorted(self.skipped_reasons.items()):
            lines.append(f"  skipped — {reason}: {count}")
        for reason, count in sorted(self.dropped_files.items()):
            examples = ", ".join(self.dropped_examples.get(reason, ()))
            more = ", …" if count > len(self.dropped_examples.get(reason, ())) else ""
            lines.append(f"  files left out of their unit — {reason}: {count} (e.g. {examples}{more})")
        lines.extend(self.notes)
        return "\n".join(lines)


@dataclass(frozen=True)
class RunPlan:
    mode: RunMode
    chunks: tuple[tuple[str, ...], ...]
    seed: int | None = None
    limit: int | None = None

    @property
    def unit_count(self) -> int:
        return sum(len(c) for c in self.chunks)

    def summary(self) -> str:
        return f"{self.mode.value} plan: {self.unit_count} units in {len(self.chunks)} requests"


@dataclass(frozen=True)
class RunResult:
    mode: RunMode
    done: int = 0
    failed: int = 0
    skipped: int = 0
    needs_review: int = 0
    usage: Usage = Usage()
    cost: Money | None = None
    elapsed_s: float = 0.0
    requests: int = 0
    interrupted: bool = False
    dry_run: bool = False
    estimate_note: str = ""  # dry run: how the tokens were estimated

    def summary(self) -> str:
        cost = f", cost {self.cost}" if self.cost else ""
        if self.dry_run:
            note = f"\n({self.estimate_note})" if self.estimate_note else ""
            return (
                f"{self.mode.value} dry run: {self.requests} requests would be sent; estimated "
                f"{self.usage.input_tokens} in / {self.usage.output_tokens} out tokens{cost}{note}"
            )
        stopped = " (stopped early; re-run to continue)" if self.interrupted else ""
        return (
            f"{self.mode.value} run: {self.done} done, {self.failed} failed, {self.needs_review} need review; "
            f"{self.requests} requests, {self.usage.input_tokens} in / {self.usage.output_tokens} out tokens"
            f"{cost}, {self.elapsed_s:.1f}s{stopped}"
        )


@dataclass(frozen=True)
class ReportData:
    """Everything a report renderer needs. Filled by the report builder from the manifest and the run."""

    job: str
    mode: RunMode
    model: str
    fields: tuple[str, ...]
    result: RunResult
    rows: tuple[Mapping[str, Any], ...] = ()  # export rows of the sampled units, possibly cut
    total_rows: int = 0
    review_by_field: Mapping[str, int] = field(default_factory=dict)  # field -> units flagged on it
    failed_reasons: Mapping[str, int] = field(default_factory=dict)
    cost: Money | None = None
    cost_per_unit: Money | None = None
    price_note: str = ""  # where the price comes from, or why there is none
    pending_units: int = 0  # units a full `run` would still process
    projected_cost: Money | None = None
    projected_time_s: float | None = None
    prefix_share: float | None = None  # share of input tokens spent on the shared system prompt + schema
    chunk_size: int = 0
    concurrency: int = 0
    config_text: str = ""
    files_per_unit: tuple[float, int] | None = None  # (average, max) when photos are grouped into units
