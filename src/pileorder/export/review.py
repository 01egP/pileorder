"""The review sheet: one line per thing a person should check: a failed check, or a unit that failed.

Columns: id, source, field, value, reason, suggestion. A unit flagged on two fields has two lines; a failed unit
has one line with an empty field and the error as the reason. Sorted by id, streamed from the manifest.
The checks' `suggestion` (the closest allowed value of an enum) is a hint for the reviewer, never applied.
"""

from __future__ import annotations

import csv
from pathlib import Path

from pileorder.export.files import atomic_write, cell
from pileorder.manifest import ALL, ManifestStore, Selection
from pileorder.models import JobSpec

COLUMNS = ("id", "source", "field", "value", "reason", "suggestion")


class ReviewExporter:
    format = "review"

    def export(
        self, store: ManifestStore, spec: JobSpec, *, out_dir: Path | None = None, selection: Selection = ALL
    ) -> Path:
        path = (out_dir or spec.output.dir) / "review.csv"
        root = spec.input.path
        with atomic_write(path, newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(COLUMNS)
            for item in store.iter_review(selection):
                source = relative_sources(item.sources, root)
                if item.status == "failed":
                    writer.writerow((item.id, source, "", "", f"failed: {item.error or 'unknown error'}", ""))
                    continue
                for f in item.check_failures:
                    writer.writerow(
                        (item.id, source, f["field"], cell(f.get("value")), f["reason"], f.get("suggestion") or "")
                    )
        return path


def relative_sources(sources: tuple[Path, ...], root: Path) -> str:
    return "; ".join(_relative(s, root) for s in sources)


def _relative(source: Path, root: Path) -> str:
    """The source as the user knows it: relative to `input.path`, or the file name when the input is one file."""
    try:
        rel = source.relative_to(root)
    except ValueError:
        return source.as_posix()
    return rel.as_posix() if rel.parts else source.name
