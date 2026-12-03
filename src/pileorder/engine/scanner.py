"""Scanner: adapter.scan → manifest. Rehashes only files whose size or mtime changed."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

from pileorder.errors import UnreadableInput
from pileorder.interfaces import InputAdapter
from pileorder.manifest import MISSING_REASON, KnownItem, ManifestStore, ScanRow
from pileorder.models import InputSpec, ScanEntry, ScanReport, SkippedEntry, UnitStatus

_SKIPPED = UnitStatus.SKIPPED.value


MAX_DROPPED_EXAMPLES = 3  # file paths shown per reason in the scan output


class Scanner:
    """`link_duplicates=False` when results depend on the path (`path_hint`, `path_fields`): two copies of a
    photo in different folders must each get their own answer, so equal content is not processed once."""

    def __init__(self, adapter: InputAdapter, store: ManifestStore, *, link_duplicates: bool = True) -> None:
        self.adapter = adapter
        self.store = store
        self.link_duplicates = link_duplicates

    def scan(self, spec: InputSpec) -> ScanReport:
        known = self.store.known_items()
        seen: set[str] = set()
        reasons: Counter[str] = Counter()
        dropped: Counter[str] = Counter()
        dropped_examples: dict[str, list[str]] = {}
        photos = 0
        new = changed = unchanged = skipped = 0

        with self.store.scan_writer() as writer:
            for entry in self.adapter.scan(spec):
                seen.add(entry.id)
                prev = known.get(entry.id)
                if isinstance(entry, SkippedEntry):
                    writer.skipped(ScanRow(entry.id, entry.sources, entry.kind, skipped_reason=entry.reason))
                    reasons[entry.reason] += 1
                    skipped += 1
                    continue

                for d in entry.dropped:
                    dropped[d.reason] += 1
                    examples = dropped_examples.setdefault(d.reason, [])
                    if len(examples) < MAX_DROPPED_EXAMPLES:
                        examples.append(f"{entry.id}: {d.source.name}")

                if _cache_hit(prev, entry):
                    unchanged += 1
                    photos += len(entry.sources)
                    continue

                try:
                    content_hash = self.adapter.fingerprint(entry)
                except UnreadableInput as e:
                    row = ScanRow(entry.id, entry.sources, entry.kind, entry.size, entry.mtime_ns)
                    writer.skipped(replace(row, skipped_reason=e.reason))
                    reasons[e.reason] += 1
                    skipped += 1
                    continue

                photos += len(entry.sources)
                row = ScanRow(entry.id, entry.sources, entry.kind, entry.size, entry.mtime_ns, content_hash)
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
            duplicates = writer.link_duplicates(enabled=self.link_duplicates)

        return ScanReport(
            total=new + changed + unchanged,
            new=new,
            changed=changed,
            unchanged=unchanged,
            skipped=skipped,
            missing=len(missing),
            duplicates=duplicates,
            skipped_reasons=dict(reasons),
            files=photos,
            dropped_files=dict(dropped),
            dropped_examples={k: tuple(v) for k, v in dropped_examples.items()},
        )


def _cache_hit(prev: KnownItem | None, entry: ScanEntry) -> bool:
    return (
        prev is not None
        and prev.status != _SKIPPED
        and prev.content_hash is not None
        and prev.size == entry.size
        and prev.mtime_ns == entry.mtime_ns
    )
