"""Scale: 10⁵ units with the fake provider — time linear in N, memory per unit small and bounded.

Slow (about a minute), so not part of the default run: `uv run pytest -m slow`.
A synthetic adapter stands in for the images one, so the test measures the engine and the manifest, not
image decoding or the disk.
"""

from __future__ import annotations

import csv
import hashlib
import textwrap
import time
import tracemalloc
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from pileorder.app import Pipeline
from pileorder.job import JobCompiler
from pileorder.manifest import ManifestStore
from pileorder.models import InputSpec, JobSpec, ScanEntry, TextPart, Unit, UnitPayload
from pileorder.providers import FakeProvider

pytestmark = pytest.mark.slow

BIG = 100_000
SMALL = 10_000
DUPLICATE_EVERY = 1_000  # every 1000th unit has the same content as the one before it

CONFIG = """
job: scale
input:
  path: ./data
model:
  provider: openai
  name: test-model
instructions: Label each photo.
fields:
  - name: title
    type: string
    required: true
    max_words: 6
  - name: category
    type: enum
    required: true
    values_file: ./categories.txt
  - name: tags
    type: list[string]
    max_items: 5
batching:
  chunk_size: 20
  concurrency: 8
"""


class SyntheticAdapter:
    """`n` units that exist only in memory: cheap to scan, hash and load."""

    kind = "image"

    def __init__(self, n: int) -> None:
        self.n = n

    def scan(self, spec: InputSpec) -> Iterator[ScanEntry]:
        for i in range(self.n):
            yield ScanEntry(f"photos/{i:06}.jpg", (spec.path / f"{i:06}.jpg",), self.kind, 1_000, 1)

    def fingerprint(self, entry: ScanEntry) -> str:
        n = int(entry.id[7:13])
        if n and n % DUPLICATE_EVERY == 0:
            n -= 1
        return hashlib.sha256(str(n).encode()).hexdigest()

    def load(self, unit: Unit, spec: JobSpec) -> UnitPayload:
        return UnitPayload(unit.id, (TextPart(f"photo {unit.id}"),))


def _pipeline(root: Path, n: int) -> Pipeline:
    root.mkdir()
    (root / "data").mkdir()
    (root / "categories.txt").write_text("Shoes\nBags\nHats\n", encoding="utf-8")
    (root / "job.yaml").write_text(textwrap.dedent(CONFIG), encoding="utf-8")
    spec = JobCompiler().compile_file(root / "job.yaml")
    return Pipeline(spec, ManifestStore.open(spec.manifest_path), SyntheticAdapter(n))


def _stages(p: Pipeline) -> dict[str, Callable[[], object]]:
    return {
        "scan": p.scan,
        "sample": lambda: p.sample(30, provider=FakeProvider()),
        "run": lambda: p.run(provider=FakeProvider()),
        "export": lambda: p.export(["csv", "jsonl"]),
    }


def _timed(root: Path, n: int) -> dict[str, float]:
    with _pipeline(root, n) as p:
        seconds = {}
        for name, stage in _stages(p).items():
            start = time.perf_counter()
            stage()
            seconds[name] = time.perf_counter() - start
        return seconds


def test_time_grows_linearly(tmp_path: Path) -> None:
    small = _timed(tmp_path / "small", SMALL)
    big = _timed(tmp_path / "big", BIG)
    factor = BIG / SMALL
    for stage in ("scan", "run", "export"):
        # Linear work gives ~1×; a per-chunk query that walks the table (O(N²) per run) gave ×4 here.
        ratio = big[stage] / (small[stage] * factor)
        assert ratio < 2.5, f"{stage}: {big[stage]:.1f}s at {BIG} vs {small[stage]:.2f}s at {SMALL} (×{ratio:.1f})"


def test_memory_per_unit_stays_small_and_results_are_complete(tmp_path: Path) -> None:
    with _pipeline(tmp_path / "job", BIG) as p:
        peaks: dict[str, int] = {}
        tracemalloc.start()
        try:
            for name, stage in _stages(p).items():
                tracemalloc.reset_peak()
                stage()
                peaks[name] = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

        # Payloads are bounded by concurrency × chunk size; what grows with N is id bookkeeping only
        # (the scan's seen-set, the run plan). Holding scan rows until the end was ~1.5 KB per unit.
        per_unit = {name: peak / BIG for name, peak in peaks.items()}
        assert per_unit["scan"] < 400, per_unit
        assert per_unit["run"] < 600, per_unit
        assert peaks["export"] < 10 * 1024 * 1024, peaks  # streamed from a cursor: no growth with N

        stats = p.status()
        assert stats["done"] == BIG and stats["pending"] == stats["failed"] == stats["skipped"] == 0, stats
        assert stats["duplicates"] == BIG // DUPLICATE_EVERY - 1  # unit 0 has no unit before it
        copy = p.store.item(f"photos/{DUPLICATE_EVERY:06}.jpg")
        assert copy.duplicate_of == f"photos/{DUPLICATE_EVERY - 1:06}.jpg" and copy.status == "done"

        with (p.spec.output.dir / "results.csv").open(newline="", encoding="utf-8") as f:
            assert sum(1 for _ in csv.DictReader(f)) == BIG


def test_seeded_sample_is_stable_at_scale(tmp_path: Path) -> None:
    with _pipeline(tmp_path / "job", BIG) as p:
        p.scan()
        first = p.planner().sample(50, seed=42).chunks
        assert p.planner().sample(50, seed=42).chunks == first
        assert p.planner().sample(50, seed=43).chunks != first
