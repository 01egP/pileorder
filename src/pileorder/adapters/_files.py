"""File walk shared by the file adapters: stable order, hidden entries skipped, size guards."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

from pileorder.models import InputSpec


def input_files(root: Path, spec: InputSpec) -> Iterator[Path]:
    """Files with one of `spec.extensions` under `root`, a folder's own files (by name) before its subfolders (by name).

    Hidden files and folders are skipped. The order is stable across runs, and every folder's files come
    together — `group_by: folder` relies on that.
    """
    extensions = {f".{e}" for e in spec.extensions}
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return
    subfolders: list[Path] = []
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_dir(follow_symlinks=False):
            subfolders.append(Path(entry.path))
        elif entry.is_file() and Path(entry.name).suffix.lower() in extensions:
            yield Path(entry.path)
    for folder in subfolders:
        yield from input_files(folder, spec)


def check_file(path: Path, spec: InputSpec) -> tuple[os.stat_result, str] | tuple[None, str]:
    """The file's stat, or None and the reason it cannot be a unit (or a member of one)."""
    try:
        st = path.stat()
    except OSError as e:
        return None, f"cannot read file: {e.strerror}"
    if st.st_size > spec.max_file_bytes:
        return None, f"larger than {round(spec.max_file_bytes / (1024 * 1024), 3):g} MB"
    if st.st_size == 0:
        return None, "empty file"
    return st, ""


def rel_path(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()
