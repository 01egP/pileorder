"""Where a unit lies: the path hint for the model and the field values taken from the path.

A unit's path is its first file relative to `input.path` (posix separators) — for a grouped unit, the first
photo of the group. Adapter-agnostic: works on `Unit.sources`, so PDF and CSV units can use it too.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

from pileorder.models import FieldSpec, JobSpec, PathHint, Unit


def unit_path(unit: Unit, root: Path) -> str:
    first = unit.sources[0]
    try:
        return first.relative_to(root).as_posix()
    except ValueError:
        return first.as_posix()


def path_hint(unit: Unit, spec: JobSpec) -> str | None:
    """Text of the `Path:` line, or None when the hint is off or there is nothing to say (file at the root)."""
    mode = spec.input.path_hint
    if mode is PathHint.NONE:
        return None
    rel = unit_path(unit, spec.input.path)
    if mode is PathHint.RELATIVE_PATH:
        return rel
    parents = PurePosixPath(rel).parent.parts
    depth = spec.input.path_hint_depth
    if depth is not None:
        parents = parents[-depth:]
    return "/".join(parents) or None


def path_values(unit: Unit, spec: JobSpec) -> dict[str, Any]:
    """Field name -> value from the path (None when the regex does not match: the `required` check sees it)."""
    rel = unit_path(unit, spec.input.path)
    return {f.name: _match(f, rel) for f in spec.path_fields}


def _match(field: FieldSpec, rel: str) -> str | None:
    assert field.from_path is not None
    m = field.from_path.search(rel)
    value = (m.group("value") or "").strip() if m else ""
    if not value:
        return None
    if field.enum is not None:  # a folder named `shoes` → the list's spelling `Shoes`; unknown values stay as is
        return field.enum.lookup.get(value.casefold(), value)
    return value
