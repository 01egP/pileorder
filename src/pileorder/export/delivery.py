"""Deliveries: `export --new` writes only what changed since the last delivery, each time into a folder of its own.

    output/deliveries/003-2026-12-11/  results.csv  review.csv  removed.csv

The folder is written under a temporary name and renamed at the end, so a folder under a real name is always
complete. Rows are the same as in the full export (`rows.py`), so delivery files can be appended to one another.
`removed.csv` lists units the client has a row for that left the pile (gone from disk, or unreadable now);
it is written only when there are some, and nothing is ever deleted from the client's table.
"""

from __future__ import annotations

import csv
import shutil
from dataclasses import dataclass
from pathlib import Path

from pileorder.export.files import atomic_write
from pileorder.export.review import relative_sources
from pileorder.manifest import ManifestStore, Selection
from pileorder.models import JobSpec

DELIVERIES_DIR = "deliveries"
REMOVED_COLUMNS = ("id", "source", "reason", "since")


@dataclass(frozen=True)
class Delivered:
    """A delivery written: its number, folder, what each format wrote, and how many units it carries."""

    id: int
    dir: Path
    outputs: tuple[Path | str, ...]
    units: int
    removed: int
    rebuilt: bool = False


def deliveries_root(spec: JobSpec) -> Path:
    return spec.output.dir / DELIVERIES_DIR


def folder_name(delivery_id: int, created_at: str) -> str:
    """`003-2026-12-11`: the number sorts the folders, the date (UTC) is for people."""
    return f"{delivery_id:03d}-{created_at[:10]}"


def temporary_folder(final: Path) -> Path:
    tmp = final.with_name(f".{final.name}.tmp")
    shutil.rmtree(tmp, ignore_errors=True)  # left by an export that was killed
    tmp.mkdir(parents=True)
    return tmp


def in_final_folder(output: Path | str, tmp: Path, final: Path) -> Path | str:
    """A path written into the temporary folder, as it is after the rename."""
    if isinstance(output, Path) and output.parent == tmp:
        return final / output.name
    return output


def write_removed(store: ManifestStore, spec: JobSpec, out_dir: Path, selection: Selection) -> Path | None:
    """`removed.csv` of a delivery, or None (and no file) when no unit left the pile."""
    path = out_dir / "removed.csv"
    count = 0
    with atomic_write(path, newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(REMOVED_COLUMNS)
        for item in store.iter_removed(selection):
            writer.writerow((item.id, relative_sources(item.sources, spec.input.path), item.reason, item.since))
            count += 1
    if not count:
        path.unlink()
        return None
    return path
