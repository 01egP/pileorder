"""SQLite manifest: the only state of a job and the boundary between stages."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from types import TracebackType

from pileorder.errors import ManifestError
from pileorder.models import UnitStatus

SCHEMA_VERSION = 1
MISSING_REASON = "no longer found on disk"


@dataclass(frozen=True)
class KnownItem:
    """What the scanner needs to know about an item already in the manifest."""

    size: int | None
    mtime_ns: int | None
    content_hash: str | None
    status: str
    error: str | None


@dataclass(frozen=True)
class ScanRow:
    id: str
    sources: tuple[Path, ...]
    kind: str
    size: int | None = None
    mtime_ns: int | None = None
    content_hash: str | None = None
    skipped_reason: str | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class ManifestStore:
    def __init__(self, conn: sqlite3.Connection, path: Path) -> None:
        self._conn = conn
        self.path = path

    @classmethod
    def open(cls, path: Path) -> ManifestStore:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            conn = sqlite3.connect(path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(resources.files("pileorder.manifest").joinpath("schema.sql").read_text("utf-8"))
            row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
            if row[0] is None:
                with conn:
                    conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
            elif row[0] > SCHEMA_VERSION:
                raise ManifestError(
                    f"{path} was written by a newer pileorder (schema {row[0]}); upgrade pileorder to use it"
                )
        except sqlite3.DatabaseError as e:
            raise ManifestError(f"cannot open manifest {path}: {e}") from e
        return cls(conn, path)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> ManifestStore:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()

    # --- scan -------------------------------------------------------------------------------------------

    def known_items(self) -> dict[str, KnownItem]:
        rows = self._conn.execute("SELECT id, size, mtime_ns, content_hash, status, error FROM items")
        return {r[0]: KnownItem(r[1], r[2], r[3], r[4], r[5]) for r in rows}

    def apply_scan(
        self,
        *,
        fresh: Iterable[ScanRow],
        touched: Iterable[ScanRow],
        skipped: Iterable[ScanRow],
        missing: Iterable[str],
    ) -> int:
        """Write one scan in a single transaction. Returns the number of duplicate units afterwards.

        `fresh` — new or changed units: (re)set to pending, previous results cleared.
        `touched` — same content, only size / mtime refreshed (results kept).
        `skipped` — unreadable or excluded, with the reason. `missing` — ids gone from disk.
        """
        now = _now()
        with self._conn:
            self._conn.executemany(
                """
                INSERT INTO items (id, source, kind, content_hash, size, mtime_ns, status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                ON CONFLICT(id) DO UPDATE SET
                    source = excluded.source, kind = excluded.kind, content_hash = excluded.content_hash,
                    size = excluded.size, mtime_ns = excluded.mtime_ns, status = 'pending', attempts = 0,
                    result_json = NULL, error = NULL, check_failures_json = NULL, needs_review = 0,
                    input_tokens = 0, output_tokens = 0, run_id = NULL, run_mode = NULL,
                    config_hash = NULL, batch_id = NULL, updated_at = excluded.updated_at
                """,
                ((r.id, _sources(r), r.kind, r.content_hash, r.size, r.mtime_ns, now) for r in fresh),
            )
            self._conn.executemany(
                "UPDATE items SET source = ?, size = ?, mtime_ns = ?, updated_at = ? WHERE id = ?",
                ((_sources(r), r.size, r.mtime_ns, now, r.id) for r in touched),
            )
            self._conn.executemany(
                """
                INSERT INTO items (id, source, kind, size, mtime_ns, status, error, updated_at)
                VALUES (?, ?, ?, ?, ?, 'skipped', ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    source = excluded.source, kind = excluded.kind, size = excluded.size,
                    mtime_ns = excluded.mtime_ns, status = 'skipped', error = excluded.error,
                    updated_at = excluded.updated_at
                """,
                ((r.id, _sources(r), r.kind, r.size, r.mtime_ns, r.skipped_reason, now) for r in skipped),
            )
            self._conn.executemany(
                "UPDATE items SET status = 'skipped', error = ?, updated_at = ? WHERE id = ?",
                ((MISSING_REASON, now, i) for i in missing),
            )
            return self._refresh_duplicates()

    def _refresh_duplicates(self) -> int:
        """Link units with equal content to one canonical unit (smallest id). O(N log N) via the index."""
        self._conn.execute("UPDATE items SET duplicate_of = NULL WHERE duplicate_of IS NOT NULL")
        cur = self._conn.execute(
            """
            UPDATE items SET duplicate_of = c.canon
            FROM (
                SELECT content_hash, MIN(id) AS canon FROM items
                WHERE status != 'skipped' AND content_hash IS NOT NULL
                GROUP BY content_hash HAVING COUNT(*) > 1
            ) AS c
            WHERE items.content_hash = c.content_hash AND items.status != 'skipped' AND items.id != c.canon
            """
        )
        return cur.rowcount

    # --- reading ----------------------------------------------------------------------------------------

    def stats(self) -> dict[str, int]:
        """Counts by status plus `duplicates`. Called at start / end / `status`, never per chunk."""
        counts = {s.value: 0 for s in UnitStatus}
        for status, n in self._conn.execute("SELECT status, COUNT(*) FROM items GROUP BY status"):
            counts[status] = n
        counts["duplicates"] = self._conn.execute(
            "SELECT COUNT(*) FROM items WHERE duplicate_of IS NOT NULL"
        ).fetchone()[0]
        return counts

    def skipped_reasons(self) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT COALESCE(error, 'unknown'), COUNT(*) FROM items WHERE status = 'skipped' GROUP BY 1"
        )
        return dict(rows.fetchall())

    def indexes(self) -> set[str]:
        rows = self._conn.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'items'")
        return {r[0] for r in rows}

    def get_status(self, unit_id: str) -> tuple[str, str | None, str | None]:
        """(status, error, duplicate_of) of one unit — for tests and diagnostics."""
        row = self._conn.execute("SELECT status, error, duplicate_of FROM items WHERE id = ?", (unit_id,)).fetchone()
        if row is None:
            raise KeyError(unit_id)
        return row[0], row[1], row[2]


def _sources(r: ScanRow) -> str:
    return json.dumps([str(p) for p in r.sources])
