"""Scanner: adapter.scan → manifest. Rehashes only files whose size or mtime changed."""

from __future__ import annotations

from collections import Counter

from pileorder.errors import UnreadableInput
from pileorder.interfaces import InputAdapter
from pileorder.manifest import MISSING_REASON, KnownItem, ManifestStore, ScanRow
from pileorder.models import InputSpec, ScanEntry, ScanReport, SkippedEntry, UnitStatus

_SKIPPED = UnitStatus.SKIPPED.value


class Scanner:
    def __init__(self, adapter: InputAdapter, store: ManifestStore) -> None:
        self.adapter = adapter
        self.store = store

    def scan(self, spec: InputSpec) -> ScanReport:
        known = self.store.known_items()
        seen: set[str] = set()
        fresh: list[ScanRow] = []
        touched: list[ScanRow] = []
        skipped: list[ScanRow] = []
        reasons: Counter[str] = Counter()
        new = changed = unchanged = 0

        for entry in self.adapter.scan(spec):
            seen.add(entry.id)
            prev = known.get(entry.id)
            if isinstance(entry, SkippedEntry):
                skipped.append(ScanRow(entry.id, (entry.source,), entry.kind, skipped_reason=entry.reason))
                reasons[entry.reason] += 1
                continue

            if _cache_hit(prev, entry):
                unchanged += 1
                continue

            try:
                content_hash = self.adapter.fingerprint(entry)
            except UnreadableInput as e:
                skipped.append(
                    ScanRow(entry.id, (entry.source,), entry.kind, entry.size, entry.mtime_ns, skipped_reason=e.reason)
                )
                reasons[e.reason] += 1
                continue

            row = ScanRow(entry.id, (entry.source,), entry.kind, entry.size, entry.mtime_ns, content_hash)
            if prev is None:
                new += 1
                fresh.append(row)
            elif prev.status != _SKIPPED and prev.content_hash == content_hash:
                unchanged += 1
                touched.append(row)  # touched on disk, same content: keep the results
            else:
                changed += 1
                fresh.append(row)

        missing = [
            unit_id
            for unit_id, item in known.items()
            if unit_id not in seen and not (item.status == _SKIPPED and item.error == MISSING_REASON)
        ]
        duplicates = self.store.apply_scan(fresh=fresh, touched=touched, skipped=skipped, missing=missing)
        return ScanReport(
            total=new + changed + unchanged,
            new=new,
            changed=changed,
            unchanged=unchanged,
            skipped=len(skipped),
            missing=len(missing),
            duplicates=duplicates,
            skipped_reasons=dict(reasons),
        )


def _cache_hit(prev: KnownItem | None, entry: ScanEntry) -> bool:
    return (
        prev is not None
        and prev.status != _SKIPPED
        and prev.content_hash is not None
        and prev.size == entry.size
        and prev.mtime_ns == entry.mtime_ns
    )
