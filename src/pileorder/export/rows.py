"""One export row per processed unit, shared by every format so they never disagree."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from pileorder.manifest import ALL, ItemRow, ManifestStore, Selection
from pileorder.models import JobSpec

LEAD_COLUMNS = ("id", "status")
TAIL_COLUMNS = ("needs_review", "review_reasons", "error")


def columns(spec: JobSpec) -> list[str]:
    return [*LEAD_COLUMNS, *(f.name for f in spec.fields), *TAIL_COLUMNS]


def export_rows(store: ManifestStore, spec: JobSpec, selection: Selection = ALL) -> Iterator[dict[str, Any]]:
    """Done and failed units in id order; a failed unit has empty fields and the reason in `error`."""
    for item in store.iter_results(selection=selection):
        yield row(item, spec)


def row(item: ItemRow, spec: JobSpec) -> dict[str, Any]:
    values = item.result or {}
    failures = item.check_failures or []
    return {
        "id": item.id,
        "status": item.status,
        **{f.name: values.get(f.name) for f in spec.fields},
        "needs_review": item.needs_review,
        "review_reasons": [review_reason(f) for f in failures],
        "error": item.error,
    }


def review_reason(failure: dict[str, Any]) -> str:
    text = f"{failure['field']}: {failure['reason']}"
    return f"{text} (closest: {failure['suggestion']})" if failure.get("suggestion") else text
