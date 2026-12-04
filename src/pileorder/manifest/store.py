"""SQLite manifest: the only state of a job and the boundary between stages."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from types import TracebackType

from pileorder.errors import ManifestError
from pileorder.models import CheckFailure, ChunkOutcome, RunMode, Unit, UnitStatus

SCHEMA_VERSION = 2
MISSING_REASON = "no longer found on disk"
MISSING_FROM_RESPONSE = "missing from the model response"
_SQL_BATCH = 500  # ids per `IN (...)`; below SQLite's parameter limit
_SCAN_BATCH = 2000  # scan rows buffered before a write (same transaction)
_CLEARED = (
    "result_json = NULL, check_failures_json = NULL, needs_review = 0, input_tokens = 0, output_tokens = 0, "
    "run_id = NULL, run_mode = NULL, config_hash = NULL, error = NULL, to_deliver = 0"
)
# A unit leaving the pile (gone from disk, or unreadable now): news for the client only if it has the row.
# Assigned in an UPDATE / upsert, so `status` and `delivered_in` are the values before the change.
_GONE_TO_DELIVER = (
    "to_deliver = CASE WHEN status = 'skipped' THEN to_deliver WHEN delivered_in IS NOT NULL THEN 1 ELSE 0 END"
)


@dataclass(frozen=True)
class KnownItem:
    """What the scanner needs to know about an item already in the manifest."""

    size: int | None
    mtime_ns: int | None
    content_hash: str | None
    status: str
    error: str | None


@dataclass(frozen=True)
class Candidate:
    """A unit the planner may put into a request: its id and how many images it carries."""

    id: str
    images: int


@dataclass(frozen=True)
class ItemRow:
    """One manifest row as stored, for tests, diagnostics and exporters."""

    id: str
    status: str
    attempts: int
    result: dict | None
    error: str | None
    check_failures: list | None
    needs_review: bool
    input_tokens: int
    output_tokens: int
    run_id: int | None
    run_mode: str | None
    config_hash: str | None
    duplicate_of: str | None


@dataclass(frozen=True)
class ReviewItem:
    """A unit for the review sheet: flagged by a check, or failed."""

    id: str
    status: str
    sources: tuple[Path, ...]
    error: str | None
    check_failures: list


@dataclass(frozen=True)
class RemovedItem:
    """A unit the client has a row for that left the pile: gone from disk, or unreadable now."""

    id: str
    sources: tuple[Path, ...]
    reason: str
    since: str


@dataclass(frozen=True)
class Selection:
    """Which units an export reads. Default: everything (`export`).

    `pending`: news not delivered yet (`export --new`). `delivery`: what the client last got in delivery N
    (`export --delivery N`); a unit sent again in a later delivery, or changed since, belongs to that one.
    """

    pending: bool = False
    delivery: int | None = None

    def results(self) -> tuple[str, tuple]:
        if self.pending:
            return f"({_PENDING_RESULT})", ()
        if self.delivery is not None:
            return "(status IN ('done', 'failed') AND delivered_in = ? AND to_deliver = 0)", (self.delivery,)
        return "status IN ('done', 'failed')", ()

    def removed(self) -> tuple[str, tuple]:
        if self.pending:
            return f"({_PENDING_REMOVED})", ()
        if self.delivery is not None:
            return "(status = 'skipped' AND delivered_in = ? AND to_deliver = 0)", (self.delivery,)
        raise ValueError("removed units belong to a delivery: use a pending or a delivery selection")


ALL = Selection()
# News for the next delivery: a full-run result (sample results are not the client's yet), or a unit gone.
_PENDING_RESULT = "to_deliver = 1 AND status IN ('done', 'failed') AND run_mode = 'full'"
_PENDING_REMOVED = "to_deliver = 1 AND status = 'skipped'"


@dataclass(frozen=True)
class DeliveryDraft:
    """A delivery being written: its number and what it carries. Recorded only when the files are written."""

    id: int
    created_at: str
    units: int
    removed: int


@dataclass(frozen=True)
class DeliveryRecord:
    id: int
    created_at: str
    formats: tuple[str, ...]
    units: int
    removed: int


@dataclass(frozen=True)
class RunRecord:
    """One row of the `runs` table: a sample or a full run, with what it did and spent."""

    id: int
    mode: str
    started_at: str
    finished_at: str | None
    done: int
    failed: int
    needs_review: int
    input_tokens: int
    output_tokens: int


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


def _schema_version(conn: sqlite3.Connection) -> int | None:
    """The manifest's schema version, or None for a new (empty) file."""
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'").fetchone()
    if exists is None:
        return None
    return conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]


def _upgrade_from_1(conn: sqlite3.Connection, schema: str) -> None:
    """Schema 1 -> 2 (delivery tracking for `export --new`), in one transaction: all of it or nothing.

    Deliveries were not tracked before, so every processed unit counts as not delivered yet: the first
    `export --new` after the upgrade sends all of them.
    """
    try:
        conn.executescript(
            "BEGIN;"
            "ALTER TABLE items ADD COLUMN delivered_in INTEGER;"
            "ALTER TABLE items ADD COLUMN to_deliver INTEGER NOT NULL DEFAULT 0;"
            "UPDATE items SET to_deliver = 1 WHERE status IN ('done', 'failed');"
            f"{schema};"
            "DELETE FROM schema_version;"
            f"INSERT INTO schema_version(version) VALUES ({SCHEMA_VERSION});"
            "COMMIT;"
        )
    except sqlite3.DatabaseError:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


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
            version = _schema_version(conn)
            if version is not None and version > SCHEMA_VERSION:
                raise ManifestError(
                    f"{path} was written by a newer pileorder (schema {version}); upgrade pileorder to use it"
                )
            schema = resources.files("pileorder.manifest").joinpath("schema.sql").read_text("utf-8")
            if version == 1:
                _upgrade_from_1(conn, schema)
            else:
                conn.executescript(schema)
                if version is None:
                    with conn:
                        conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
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

    @contextmanager
    def scan_writer(self) -> Iterator[ScanWriter]:
        """One scan as a single transaction, written in batches so memory stays flat on big folders.

        Commits when the block ends normally; any exception rolls the whole scan back.
        """
        with self._conn:
            writer = ScanWriter(self._conn, _now())
            yield writer
            writer.flush()

    # --- run: planning ----------------------------------------------------------------------------------

    def sample_candidates(self) -> list[Candidate]:
        """Canonical units a sample may pick: pending ones (call `reset_sample` first). Sorted by id."""
        return self._candidates("status = 'pending'", ())

    def full_candidates(self, config_hash: str, *, retry_failed: bool, force: bool) -> list[Candidate]:
        """Canonical units a full run must process, sorted by id.

        Pending units; sample results made with another config; failed units with `retry_failed`; full results
        made with another config with `force`.
        """
        where = """
            status = 'pending'
            OR (status = 'done' AND run_mode = 'sample' AND config_hash IS NOT ?)
            OR (? AND status = 'failed')
            OR (? AND status = 'done' AND run_mode = 'full' AND config_hash IS NOT ?)
        """
        return self._candidates(f"({where})", (config_hash, int(retry_failed), int(force), config_hash))

    def _candidates(self, where: str, params: tuple) -> list[Candidate]:
        rows = self._conn.execute(
            f"""
            SELECT id, json_array_length(source) FROM items
            WHERE duplicate_of IS NULL AND {where}
            ORDER BY id
            """,
            params,
        )
        return [Candidate(r[0], r[1] or 1) for r in rows]

    def stale_full_count(self, config_hash: str) -> int:
        """Units whose full-run result was produced by a different config."""
        return self._conn.execute(
            "SELECT COUNT(*) FROM items WHERE status = 'done' AND run_mode = 'full' AND config_hash IS NOT ?",
            (config_hash,),
        ).fetchone()[0]

    def reset_sample(self) -> int:
        """Return the previous sample's units to pending (results cleared). Full-run results are untouched."""
        with self._conn:
            cur = self._conn.execute(
                f"""
                UPDATE items SET {_CLEARED}, status = 'pending', attempts = 0, updated_at = ?
                WHERE run_mode = 'sample' AND status IN ('done', 'failed')
                """,
                (_now(),),
            )
        return cur.rowcount

    def adopt_sample(self, config_hash: str) -> int:
        """Sample results made with the current config become part of the full run (and survive `sample`)."""
        with self._conn:
            cur = self._conn.execute(
                "UPDATE items SET run_mode = 'full' WHERE run_mode = 'sample' AND status = 'done' AND config_hash = ?",
                (config_hash,),
            )
        return cur.rowcount

    def units(self, ids: list[str] | tuple[str, ...]) -> list[Unit]:
        """Load units by id, in the given order."""
        found: dict[str, Unit] = {}
        for start in range(0, len(ids), _SQL_BATCH):
            part = ids[start : start + _SQL_BATCH]
            marks = ",".join("?" * len(part))
            rows = self._conn.execute(
                f"SELECT id, source, kind, content_hash, duplicate_of FROM items WHERE id IN ({marks})", part
            )
            for r in rows:
                found[r[0]] = Unit(r[0], tuple(Path(p) for p in json.loads(r[1])), r[2], r[3] or "", r[4])
        missing = [i for i in ids if i not in found]
        if missing:
            raise ManifestError(f"units not in the manifest: {', '.join(missing[:5])}")
        return [found[i] for i in ids]

    # --- run: writing -----------------------------------------------------------------------------------

    def begin_run(self, mode: RunMode, config_hash: str) -> int:
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO runs (mode, config_hash, started_at) VALUES (?, ?, ?)", (mode.value, config_hash, _now())
            )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def finish_run(
        self, run_id: int, *, done: int, failed: int, needs_review: int, input_tokens: int, output_tokens: int
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                UPDATE runs SET finished_at = ?, done = ?, failed = ?, needs_review = ?, input_tokens = ?,
                                output_tokens = ?
                WHERE run_id = ?
                """,
                (_now(), done, failed, needs_review, input_tokens, output_tokens, run_id),
            )

    def commit_chunk(
        self,
        outcome: ChunkOutcome,
        *,
        run_id: int,
        mode: RunMode,
        config_hash: str,
        give_up: dict[str, str],
    ) -> None:
        """Write one chunk in a single transaction.

        Every unit of the chunk gets `attempts + 1`. Done units get their result; units in `give_up` become
        `failed` with the reason; the rest stay `pending` with the last error (the orchestrator retries them).
        Final results are copied to the duplicates of these units.
        """
        now = _now()
        done_ids = [r.unit_id for r in outcome.done]
        retry_errors = {**{i: MISSING_FROM_RESPONSE for i in outcome.missing_ids}, **outcome.invalid}
        with self._conn:
            self._conn.executemany(
                """
                UPDATE items SET status = 'done', attempts = attempts + 1, result_json = ?, error = NULL,
                    check_failures_json = ?, needs_review = ?, input_tokens = ?, output_tokens = ?, run_id = ?,
                    run_mode = ?, config_hash = ?, to_deliver = 1, updated_at = ?
                WHERE id = ?
                """,
                (
                    (
                        json.dumps(dict(r.values), ensure_ascii=False),
                        json.dumps([_failure(f) for f in r.check_failures], ensure_ascii=False)
                        if r.check_failures
                        else None,
                        int(r.needs_review),
                        r.usage.input_tokens,
                        r.usage.output_tokens,
                        run_id,
                        mode.value,
                        config_hash,
                        now,
                        r.unit_id,
                    )
                    for r in outcome.done
                ),
            )
            self._conn.executemany(
                """
                UPDATE items SET status = 'failed', attempts = attempts + 1, error = ?, result_json = NULL,
                    check_failures_json = NULL, needs_review = 0, input_tokens = 0, output_tokens = 0, run_id = ?,
                    run_mode = ?, config_hash = ?, to_deliver = 1, updated_at = ?
                WHERE id = ?
                """,
                (
                    (reason, run_id, mode.value, config_hash, now, unit_id)
                    for unit_id, reason in give_up.items()
                ),
            )
            self._conn.executemany(
                "UPDATE items SET attempts = attempts + 1, error = ?, updated_at = ? WHERE id = ?",
                ((reason, now, unit_id) for unit_id, reason in retry_errors.items() if unit_id not in give_up),
            )
            self._copy_to_duplicates([*done_ids, *give_up])

    def unlink_duplicates(self) -> int:
        """Drop every duplicate link (config now depends on the path); pending copies are processed themselves."""
        with self._conn:
            return self._conn.execute("UPDATE items SET duplicate_of = NULL WHERE duplicate_of IS NOT NULL").rowcount

    def sync_duplicates(self) -> int:
        """Give pending duplicates the final result of their canonical unit (e.g. found by a later scan)."""
        with self._conn:
            return self._copy_to_duplicates(None)

    def _copy_to_duplicates(self, canonical_ids: list[str] | None) -> int:
        # `+c.status` keeps SQLite off `idx_items_status` for the canonical row: once most items are `done`,
        # that index walks every done row, and this runs after each chunk: O(N) per chunk, O(N²) per run.
        # Without it the join goes through the primary key and `idx_items_duplicate_of`.
        sql = """
            UPDATE items SET status = c.status, result_json = c.result_json, error = c.error,
                check_failures_json = c.check_failures_json, needs_review = c.needs_review, input_tokens = 0,
                output_tokens = 0, run_id = c.run_id, run_mode = c.run_mode, config_hash = c.config_hash,
                to_deliver = 1, updated_at = c.updated_at
            FROM items AS c
            WHERE items.duplicate_of = c.id AND +c.status IN ('done', 'failed') AND items.status != 'skipped'
        """
        if canonical_ids is None:
            return self._conn.execute(sql + " AND items.status = 'pending'").rowcount
        total = 0
        for start in range(0, len(canonical_ids), _SQL_BATCH):
            part = canonical_ids[start : start + _SQL_BATCH]
            if part:
                marks = ",".join("?" * len(part))
                total += self._conn.execute(sql + f" AND c.id IN ({marks})", part).rowcount
        return total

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

    def item(self, unit_id: str) -> ItemRow:
        row = self._conn.execute(f"SELECT {_ITEM_COLUMNS} FROM items WHERE id = ?", (unit_id,)).fetchone()
        if row is None:
            raise KeyError(unit_id)
        return _item_row(row)

    def iter_results(self, *, run_mode: str | None = None, selection: Selection = ALL) -> Iterator[ItemRow]:
        """Processed units (`done` and `failed`, duplicates included), ordered by id, streamed from a cursor.

        Memory stays flat in N: rows are fetched as the caller iterates. `run_mode` limits it to one kind of run,
        `selection` to the units of a delivery.
        """
        where, params = selection.results()
        if run_mode:
            where, params = f"{where} AND run_mode = ?", (*params, run_mode)
        cursor = self._conn.execute(f"SELECT {_ITEM_COLUMNS} FROM items WHERE {where} ORDER BY id", params)
        try:
            while rows := cursor.fetchmany(_SQL_BATCH):
                yield from (_item_row(r) for r in rows)
        finally:
            cursor.close()

    def iter_review(self, selection: Selection = ALL) -> Iterator[ReviewItem]:
        """Units a person should look at (flagged by checks via `needs_review`, or failed), by id, streamed."""
        where, params = "needs_review = 1 OR status = 'failed'", ()
        if selection != ALL:
            scope, params = selection.results()
            where = f"({where}) AND {scope}"
        cursor = self._conn.execute(
            f"SELECT id, status, source, error, check_failures_json FROM items WHERE {where} ORDER BY id", params
        )
        try:
            while rows := cursor.fetchmany(_SQL_BATCH):
                for r in rows:
                    sources = tuple(Path(x) for x in json.loads(r[2]))
                    yield ReviewItem(r[0], r[1], sources, r[3], json.loads(r[4]) if r[4] else [])
        finally:
            cursor.close()

    def iter_removed(self, selection: Selection) -> Iterator[RemovedItem]:
        """Units of a delivery that left the pile since the client got them, by id, streamed."""
        where, params = selection.removed()
        cursor = self._conn.execute(
            f"SELECT id, source, error, updated_at FROM items WHERE {where} ORDER BY id", params
        )
        try:
            while rows := cursor.fetchmany(_SQL_BATCH):
                for r in rows:
                    sources = tuple(Path(x) for x in json.loads(r[1]))
                    yield RemovedItem(r[0], sources, r[2] or "skipped", r[3])
        finally:
            cursor.close()

    # --- deliveries (`export --new`) ----------------------------------------------------------------------

    def undelivered(self) -> tuple[int, int]:
        """(results, removed units) waiting for the next delivery."""
        row = self._conn.execute(
            f"""
            SELECT COALESCE(SUM({_PENDING_RESULT}), 0), COALESCE(SUM({_PENDING_REMOVED}), 0)
            FROM items WHERE to_deliver = 1
            """
        ).fetchone()
        return int(row[0]), int(row[1])

    @contextmanager
    def delivery(self, formats: Iterable[str]) -> Iterator[DeliveryDraft | None]:
        """One delivery as one transaction: yields what it carries (None if nothing), the caller writes the files
        from `Selection(pending=True)`, and on a normal exit the units are marked delivered and the delivery
        recorded. Any exception rolls it all back, so a failed export can simply be repeated.

        The files are read in the same transaction as the marks are written. If a run wrote to the manifest
        meanwhile, SQLite refuses the marks (the snapshot is stale) and nothing is recorded: no unit is marked
        delivered without being in the files.
        """
        if self._conn.in_transaction:
            raise ManifestError("a delivery cannot start inside another manifest transaction")
        self._conn.execute("BEGIN")
        try:
            units, removed = self.undelivered()
            if not (units or removed):
                yield None
                self._conn.rollback()
                return
            last = self._conn.execute("SELECT COALESCE(MAX(delivery_id), 0) FROM deliveries").fetchone()[0]
            draft = DeliveryDraft(last + 1, _now(), units, removed)
            yield draft
            try:
                self._conn.execute(
                    "INSERT INTO deliveries (delivery_id, created_at, formats, units, removed) VALUES (?, ?, ?, ?, ?)",
                    (draft.id, draft.created_at, json.dumps(list(formats)), units, removed),
                )
                self._conn.execute(
                    f"""
                    UPDATE items SET delivered_in = ?, to_deliver = 0
                    WHERE ({_PENDING_RESULT}) OR ({_PENDING_REMOVED})
                    """,
                    (draft.id,),
                )
                self._conn.commit()
            except sqlite3.OperationalError as e:  # stale snapshot or lock: a run wrote meanwhile
                raise ManifestError(
                    f"the manifest changed while exporting (is a run going?), nothing was marked delivered: {e}"
                ) from e
        except BaseException:
            if self._conn.in_transaction:
                self._conn.rollback()
            raise

    def get_delivery(self, delivery_id: int) -> DeliveryRecord | None:
        row = self._conn.execute(
            "SELECT delivery_id, created_at, formats, units, removed FROM deliveries WHERE delivery_id = ?",
            (delivery_id,),
        ).fetchone()
        return None if row is None else _delivery_record(row)

    def last_delivery(self) -> DeliveryRecord | None:
        row = self._conn.execute(
            "SELECT delivery_id, created_at, formats, units, removed FROM deliveries "
            "ORDER BY delivery_id DESC LIMIT 1"
        ).fetchone()
        return None if row is None else _delivery_record(row)

    def last_run(self) -> RunRecord | None:
        row = self._conn.execute(
            """
            SELECT run_id, mode, started_at, finished_at, done, failed, needs_review, input_tokens, output_tokens
            FROM runs ORDER BY run_id DESC LIMIT 1
            """
        ).fetchone()
        return None if row is None else RunRecord(*row)

    def files_per_unit(self, *, run_mode: str) -> tuple[float, int] | None:
        """Average and largest number of files per processed unit of one kind of run, or None if there is none."""
        row = self._conn.execute(
            """
            SELECT AVG(json_array_length(source)), MAX(json_array_length(source)) FROM items
            WHERE status IN ('done', 'failed') AND run_mode = ?
            """,
            (run_mode,),
        ).fetchone()
        return None if row[0] is None else (float(row[0]), int(row[1]))

    def spent_tokens(self) -> tuple[int, int]:
        """Input / output tokens of every run so far, retries and replaced samples included."""
        row = self._conn.execute("SELECT COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0) FROM runs")
        return tuple(row.fetchone())  # type: ignore[return-value]

    def get_status(self, unit_id: str) -> tuple[str, str | None, str | None]:
        """(status, error, duplicate_of) of one unit, for tests and diagnostics."""
        row = self._conn.execute("SELECT status, error, duplicate_of FROM items WHERE id = ?", (unit_id,)).fetchone()
        if row is None:
            raise KeyError(unit_id)
        return row[0], row[1], row[2]


_ITEM_COLUMNS = (
    "id, status, attempts, result_json, error, check_failures_json, needs_review, input_tokens, output_tokens, "
    "run_id, run_mode, config_hash, duplicate_of"
)


class ScanWriter:
    """Buffers scan rows and writes them every `_SCAN_BATCH` rows, inside the transaction of `scan_writer`.

    `fresh`: new or changed units: (re)set to pending, previous results cleared.
    `touched`: same content, only size / mtime refreshed (results kept).
    `skipped`: unreadable or excluded, with the reason. `missing`: ids gone from disk.
    """

    def __init__(self, conn: sqlite3.Connection, now: str) -> None:
        self._conn = conn
        self._now = now
        self._fresh: list[ScanRow] = []
        self._touched: list[ScanRow] = []
        self._skipped: list[ScanRow] = []

    def fresh(self, row: ScanRow) -> None:
        self._fresh.append(row)
        self._maybe_flush()

    def touched(self, row: ScanRow) -> None:
        self._touched.append(row)
        self._maybe_flush()

    def skipped(self, row: ScanRow) -> None:
        self._skipped.append(row)
        self._maybe_flush()

    def missing(self, ids: Iterable[str]) -> None:
        self._conn.executemany(
            f"UPDATE items SET {_GONE_TO_DELIVER}, status = 'skipped', error = ?, updated_at = ? WHERE id = ?",
            ((MISSING_REASON, self._now, i) for i in ids),
        )

    def link_duplicates(self, *, enabled: bool = True) -> int:
        """Link units with equal content to one canonical unit (smallest id). Returns how many are linked.

        `enabled=False` only clears old links: every unit is processed on its own.
        """
        self.flush()
        self._conn.execute("UPDATE items SET duplicate_of = NULL WHERE duplicate_of IS NOT NULL")
        if not enabled:
            return 0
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

    def _maybe_flush(self) -> None:
        if len(self._fresh) + len(self._touched) + len(self._skipped) >= _SCAN_BATCH:
            self.flush()

    def flush(self) -> None:
        now = self._now
        self._conn.executemany(
            """
            INSERT INTO items (id, source, kind, content_hash, size, mtime_ns, status, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
            ON CONFLICT(id) DO UPDATE SET
                source = excluded.source, kind = excluded.kind, content_hash = excluded.content_hash,
                size = excluded.size, mtime_ns = excluded.mtime_ns, status = 'pending', attempts = 0,
                result_json = NULL, error = NULL, check_failures_json = NULL, needs_review = 0,
                input_tokens = 0, output_tokens = 0, run_id = NULL, run_mode = NULL,
                config_hash = NULL, batch_id = NULL, to_deliver = 0, updated_at = excluded.updated_at
            """,
            ((r.id, _sources(r), r.kind, r.content_hash, r.size, r.mtime_ns, now) for r in self._fresh),
        )
        self._conn.executemany(
            "UPDATE items SET source = ?, size = ?, mtime_ns = ?, updated_at = ? WHERE id = ?",
            ((_sources(r), r.size, r.mtime_ns, now, r.id) for r in self._touched),
        )
        self._conn.executemany(
            f"""
            INSERT INTO items (id, source, kind, size, mtime_ns, status, error, updated_at)
            VALUES (?, ?, ?, ?, ?, 'skipped', ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                {_GONE_TO_DELIVER},
                source = excluded.source, kind = excluded.kind, size = excluded.size,
                mtime_ns = excluded.mtime_ns, status = 'skipped', error = excluded.error,
                updated_at = excluded.updated_at
            """,
            ((r.id, _sources(r), r.kind, r.size, r.mtime_ns, r.skipped_reason, now) for r in self._skipped),
        )
        self._fresh.clear()
        self._touched.clear()
        self._skipped.clear()


def _item_row(row: tuple) -> ItemRow:
    return ItemRow(
        id=row[0],
        status=row[1],
        attempts=row[2],
        result=json.loads(row[3]) if row[3] else None,
        error=row[4],
        check_failures=json.loads(row[5]) if row[5] else None,
        needs_review=bool(row[6]),
        input_tokens=row[7],
        output_tokens=row[8],
        run_id=row[9],
        run_mode=row[10],
        config_hash=row[11],
        duplicate_of=row[12],
    )


def _delivery_record(row: tuple) -> DeliveryRecord:
    return DeliveryRecord(row[0], row[1], tuple(json.loads(row[2])), row[3], row[4])


def _sources(r: ScanRow) -> str:
    return json.dumps([str(p) for p in r.sources])


def _failure(f: CheckFailure) -> dict:
    return {"field": f.field, "value": f.value, "reason": f.reason, "suggestion": f.suggestion}
