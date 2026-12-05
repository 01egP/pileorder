"""CSV, JSON and JSON Lines exporters. All stream rows from a manifest cursor: memory stays flat in N.

Files are written next to the final name and renamed at the end, so an interrupted export never leaves
a half-written file under the real name.
"""

from __future__ import annotations

import csv
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

from pileorder.export.rows import columns, export_rows
from pileorder.manifest import ALL, ManifestStore, Selection
from pileorder.models import JobSpec

LIST_SEPARATOR = "; "


@contextmanager
def atomic_write(path: Path, newline: str | None = None) -> Iterator[IO[str]]:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline=newline) as fh:
            yield fh
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return LIST_SEPARATOR.join(cell(v) for v in value)
    return str(value)


class CsvExporter:
    """One row per unit, fields flattened; lists joined with `; `; `needs_review` as true / false."""

    format = "csv"

    def export(
        self, store: ManifestStore, spec: JobSpec, *, out_dir: Path | None = None, selection: Selection = ALL
    ) -> Path:
        path = (out_dir or spec.output.dir) / "results.csv"
        with atomic_write(path, newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(columns(spec))
            for r in export_rows(store, spec, selection):
                writer.writerow(cell(v) for v in r.values())
        return path


class JsonExporter:
    """A JSON array written item by item (never built in memory)."""

    format = "json"

    def export(
        self, store: ManifestStore, spec: JobSpec, *, out_dir: Path | None = None, selection: Selection = ALL
    ) -> Path:
        path = (out_dir or spec.output.dir) / "results.json"
        with atomic_write(path) as fh:
            fh.write("[")
            for n, r in enumerate(export_rows(store, spec, selection)):
                fh.write(",\n  " if n else "\n  ")
                fh.write(json.dumps(r, ensure_ascii=False))
            fh.write("\n]\n")
        return path


class JsonLinesExporter:
    format = "jsonl"

    def export(
        self, store: ManifestStore, spec: JobSpec, *, out_dir: Path | None = None, selection: Selection = ALL
    ) -> Path:
        path = (out_dir or spec.output.dir) / "results.jsonl"
        with atomic_write(path) as fh:
            for r in export_rows(store, spec, selection):
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        return path
