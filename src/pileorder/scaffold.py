"""`pileorder init`: a job folder from a template packaged with pileorder.

Templates live in `pileorder/data/templates/<name>/` plus the files every template shares in `common/`.
Dotfiles are stored without the dot (`gitignore`, `env.example`) so they do not act on this repository or the build,
and empty folders are made here, since git and wheels do not keep them. Existing files are never replaced
unless `force` is set; `.env` is never written at all.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

from pileorder.errors import PileorderError

TEMPLATES = ("images", "pdf", "csv")
DEFAULT_TEMPLATE = "images"
FOLDERS = ("input", "output")
RENAMES = {"gitignore": ".gitignore", "env.example": ".env.example"}
JOB_NAME_MARK = "__JOB_NAME__"
INPUT_STEP_MARK = "__INPUT_STEP__"
INPUT_STEPS = {
    "images": "Put the photos into `input/` (subfolders are fine). Several photos of one item: see `group_by` "
    "in `job.yaml`.",
    "pdf": "Put the PDF documents into `input/` (subfolders are fine).",
    "csv": "Replace `input/items.csv` with your spreadsheet saved as CSV (or point `input.path` at it), then set "
    "`id_column` and `text_columns` in `job.yaml` to its column names.",
}


class InitError(PileorderError):
    """`init` cannot make the folder (an unknown template, a file where the folder should be)."""

    exit_code = 2


@dataclass
class InitResult:
    directory: Path
    template: str
    written: list[Path] = field(default_factory=list)
    replaced: list[Path] = field(default_factory=list)
    kept: list[Path] = field(default_factory=list)  # existed already, left as they were


def init_job(directory: Path, template: str = DEFAULT_TEMPLATE, *, force: bool = False) -> InitResult:
    if template not in TEMPLATES:
        raise InitError(f"unknown template '{template}'. Available: {', '.join(TEMPLATES)}")
    directory = Path(directory)
    if directory.exists() and not directory.is_dir():
        raise InitError(f"{directory} is a file, not a folder")
    root = files("pileorder.data").joinpath("templates")
    sources = {**_tree(root.joinpath("common")), **_tree(root.joinpath(template))}

    result = InitResult(directory, template)
    for name in FOLDERS:
        target = directory / name
        if target.exists() and not target.is_dir():
            raise InitError(f"{target} is a file; init needs a folder there")
    for rel in sources:
        target = directory / rel
        if target.is_dir():
            raise InitError(f"{target} is a folder; init needs a file there")
    for name in FOLDERS:
        (directory / name).mkdir(parents=True, exist_ok=True)

    for rel, source in sorted(sources.items()):
        target = directory / rel
        existed = target.exists()
        if existed and not force:
            result.kept.append(target)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_fill(rel, source.read_bytes(), directory, template))
        (result.replaced if existed else result.written).append(target)
    return result


def job_name(directory: Path) -> str:
    """The folder's name as a job name: lowercase words joined by `-`; `my-job` when nothing is left."""
    name = re.sub(r"[^a-z0-9]+", "-", Path(directory).resolve().name.lower()).strip("-")
    return name or "my-job"


def _tree(folder: Traversable, prefix: str = "") -> dict[str, Traversable]:
    """Every file under `folder`, keyed by its path in the new job folder (dotfiles renamed)."""
    out: dict[str, Traversable] = {}
    for entry in folder.iterdir():
        if entry.name == "__pycache__":
            continue
        if entry.is_dir():
            out.update(_tree(entry, f"{prefix}{entry.name}/"))
        else:
            out[prefix + RENAMES.get(entry.name, entry.name)] = entry
    return out


def _fill(rel: str, data: bytes, directory: Path, template: str) -> bytes:
    if rel == "job.yaml":
        return data.replace(JOB_NAME_MARK.encode(), job_name(directory).encode())
    if rel == "NEXT_STEPS.md":
        return data.replace(INPUT_STEP_MARK.encode(), INPUT_STEPS[template].encode())
    return data
