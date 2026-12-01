"""Scanner: adapter.scan → manifest. Rehashes only files whose size or mtime changed."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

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
        reasons: Counter[str] = Counter()
        new = changed = unchanged = skipped = 0

        with self.store.scan_writer() as writer:
            for entry in self.adapter.scan(spec):
                seen.add(entry.id)
                prev = known.get(entry.id)
                if isinstance(entry, SkippedEntry):
                    writer.skipped(ScanRow(entry.id, (entry.source,), entry.kind, skipped_reason=entry.reason))
                    reasons[entry.reason] += 1
                    skipped += 1
                    continue

                if _cache_hit(prev, entry):
                    unchanged += 1
                    continue

                try:
                    content_hash = self.adapter.fingerprint(entry)
                except UnreadableInput as e:
                    row = ScanRow(entry.id, (entry.source,), entry.kind, entry.size, entry.mtime_ns)
                    writer.skipped(replace(row, skipped_reason=e.reason))
                    reasons[e.reason] += 1
                    skipped += 1
                    continue

                row = ScanRow(entry.id, (entry.source,), entry.kind, entry.size, entry.mtime_ns, content_hash)
                if prev is None:
                    new += 1
                    writer.fresh(row)
                elif prev.status != _SKIPPED and prev.content_hash == content_hash:
                    unchanged += 1
                    writer.touched(row)  # touched on disk, same content: keep the results
                else:
                    changed += 1
                    writer.fresh(row)

            missing = [
                unit_id
                for unit_id, item in known.items()
                if unit_id not in seen and not (item.status == _SKIPPED and item.error == MISSING_REASON)
            ]
            writer.missing(missing)
            duplicates = writer.link_duplicates()

        return ScanReport(
            total=new + changed + unchanged,
            new=new,
            changed=changed,
            unchanged=unchanged,
            skipped=skipped,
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
