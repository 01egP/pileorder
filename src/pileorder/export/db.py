"""The database writer: done units upserted by id into a SQLite or Postgres table.

The database is treated as the fragile side. Export is its own stage after the run (never next to model calls),
rows go in batches of `batch_size`, one transaction per batch, and a batch that hits a connection or lock error
is retried on a fresh connection. Upsert by id makes a retry, or a second export, safe: a row is written again,
never twice.

Only `done` units are written: a failed unit has no values, and an upsert of empty fields would wipe a row the
client already has. Failed units are listed in the review sheet instead.

The URL comes from the environment (`PILEORDER_DB_URL` by default, `.env` is read first), so a password never
sits in the config. SQLite uses the standard library; Postgres needs the optional `psycopg` driver
(`pip install "pileorder[postgres]"`).
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pileorder.errors import ConfigError, ExportError
from pileorder.export.rows import columns, export_rows
from pileorder.manifest import ALL, ManifestStore, Selection
from pileorder.models import DbSpec, FieldType, JobSpec

_BACKOFF_SECONDS = (0.5, 1.0, 2.0, 4.0)

# Column types for a table pileorder creates itself. An existing table is used as it is.
_SQLITE_TYPES = {
    FieldType.STRING: "TEXT",
    FieldType.ENUM: "TEXT",
    FieldType.DATE: "TEXT",
    FieldType.INTEGER: "INTEGER",
    FieldType.NUMBER: "REAL",
    FieldType.BOOLEAN: "INTEGER",
    FieldType.LIST_STRING: "TEXT",  # JSON array
}
_POSTGRES_TYPES = {
    FieldType.STRING: "TEXT",
    FieldType.ENUM: "TEXT",
    FieldType.DATE: "TEXT",
    FieldType.INTEGER: "BIGINT",
    FieldType.NUMBER: "DOUBLE PRECISION",
    FieldType.BOOLEAN: "BOOLEAN",
    FieldType.LIST_STRING: "JSONB",
}
_FIXED_COLUMNS = {
    "id": (FieldType.STRING, True),
    "status": (FieldType.STRING, False),
    "needs_review": (FieldType.BOOLEAN, False),
    "review_reasons": (FieldType.LIST_STRING, False),
    "error": (FieldType.STRING, False),
}


class DbExporter:
    format = "db"

    def __init__(self, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def export(
        self, store: ManifestStore, spec: JobSpec, *, out_dir: Path | None = None, selection: Selection = ALL
    ) -> str:
        db, url, backend = _target(spec)
        mapping = _mapping(spec, db)
        types = _types(spec)
        failed = 0

        def done_rows() -> Iterator[tuple[Any, ...]]:
            nonlocal failed
            for r in export_rows(store, spec, selection):
                if r["status"] == "done":
                    yield _values(r, mapping)
                else:
                    failed += 1

        writer = _BatchWriter(backend, url, db, mapping, types, self._sleep)
        written = writer.write(done_rows())
        note = f" ({failed} failed units left out, see review.csv)" if failed else ""
        return f"{written} rows to table {db.table} in {backend.display(url)}{note}"


def check_db_target(spec: JobSpec) -> None:
    """Fail on missing settings, a missing URL or a missing driver before any export file is written."""
    _target(spec)


def _target(spec: JobSpec) -> tuple[DbSpec, str, _Backend]:
    db = spec.output.db
    if db is None:
        raise ConfigError("the db format needs `output.db` with at least `table`")
    url = _url(db)
    return db, url, _backend(url)


def _url(db: DbSpec) -> str:
    if db.url is not None:
        return db.url
    url = os.environ.get(db.url_env, "").strip()
    if not url:
        raise ConfigError(
            f"no database URL: set {db.url_env} in .env (sqlite:///path/to/file.db or "
            "postgresql://user:password@host:5432/dbname), or `output.db.url` for SQLite"
        )
    return url


def _mapping(spec: JobSpec, db: DbSpec) -> dict[str, str]:
    """Export column -> table column, in export order."""
    if not db.columns:
        return {c: c for c in columns(spec)}
    return {c: db.columns[c] for c in columns(spec) if c in db.columns}


def _types(spec: JobSpec) -> dict[str, FieldType]:
    return {
        **{name: t for name, (t, _) in _FIXED_COLUMNS.items()},
        **{f.name: f.type for f in spec.fields},
    }


def _values(row: dict[str, Any], mapping: dict[str, str]) -> tuple[Any, ...]:
    return tuple(_value(row[c]) for c in mapping)


def _value(v: Any) -> Any:
    if isinstance(v, list):
        return json.dumps(v, ensure_ascii=False)
    return v


def _batches(rows: Iterable[tuple[Any, ...]], size: int) -> Iterator[list[tuple[Any, ...]]]:
    it = iter(rows)
    while batch := list(islice(it, size)):
        yield batch


class _BatchWriter:
    def __init__(
        self,
        backend: _Backend,
        url: str,
        db: DbSpec,
        mapping: dict[str, str],
        types: dict[str, FieldType],
        sleep: Callable[[float], None],
    ) -> None:
        self.backend = backend
        self.url = url
        self.db = db
        self.mapping = mapping
        self.types = types
        self.sleep = sleep
        self.conn: Any = None

    def write(self, rows: Iterable[tuple[Any, ...]]) -> int:
        self.conn = self._connect()
        try:
            self._prepare_table()
            sql = self._upsert_sql()
            written = 0
            for batch in _batches(rows, self.db.batch_size):
                self._write_batch(sql, batch, written)
                written += len(batch)
            return written
        finally:
            self._close()

    def _connect(self) -> Any:
        try:
            return self.backend.connect(self.url)
        except self.backend.errors as e:
            raise ExportError(f"cannot connect to {self.backend.display(self.url)}: {_first_line(e)}") from e

    def _close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001 - a broken connection may fail to close; nothing is left to save
                pass
            self.conn = None

    def _prepare_table(self) -> None:
        table = _quote_table(self.db.table)
        existing = self.backend.table_columns(self.conn, self.db.table)
        if existing is None:
            if not self.db.create_table:
                raise ExportError(f"table {self.db.table} does not exist (and `create_table` is off)")
            cols = []
            for export_col, table_col in self.mapping.items():
                sql_type = self.backend.types[self.types[export_col]]
                key = " PRIMARY KEY" if export_col == "id" else ""
                cols.append(f"{_quote(table_col)} {sql_type}{key}")
            self.conn.execute(f"CREATE TABLE {table} ({', '.join(cols)})")
            self.conn.commit()
            return
        missing = [c for c in self.mapping.values() if c.lower() not in existing]
        if missing:
            raise ExportError(
                f"table {self.db.table} has no columns {', '.join(missing)}. Add them, or map the export columns "
                "to existing ones with `output.db.columns`"
            )

    def _upsert_sql(self) -> str:
        cols = list(self.mapping.values())
        id_col = self.mapping["id"]
        p = self.backend.placeholder
        insert = (
            f"INSERT INTO {_quote_table(self.db.table)} ({', '.join(_quote(c) for c in cols)}) "
            f"VALUES ({', '.join(p for _ in cols)}) ON CONFLICT ({_quote(id_col)}) "
        )
        updates = [f"{_quote(c)} = excluded.{_quote(c)}" for c in cols if c != id_col]
        return insert + (f"DO UPDATE SET {', '.join(updates)}" if updates else "DO NOTHING")

    def _write_batch(self, sql: str, batch: Sequence[tuple[Any, ...]], written: int) -> None:
        for attempt in range(1, self.db.max_attempts + 1):
            try:
                if self.conn is None:
                    self.conn = self.backend.connect(self.url)
                cur = self.conn.cursor()
                try:
                    cur.executemany(sql, batch)
                finally:
                    cur.close()
                self.conn.commit()
                return
            except self.backend.errors as e:
                self._rollback()
                if not self.backend.is_transient(e):
                    raise ExportError(f"database write failed: {_first_line(e)}{self._hint(e)}") from e
                if attempt == self.db.max_attempts:
                    raise ExportError(
                        f"database write failed after {attempt} attempts: {_first_line(e)}. {written} rows were "
                        "written before it; run export again, rows are matched by id"
                    ) from e
                self._close()  # the next attempt starts on a fresh connection
                self.sleep(_BACKOFF_SECONDS[min(attempt - 1, len(_BACKOFF_SECONDS) - 1)])

    def _hint(self, e: BaseException) -> str:
        text = str(e).lower()
        if "on conflict" in text or "unique" in text:
            return f". The column {self.mapping['id']} needs a primary key or a unique index for upsert"
        return ""

    def _rollback(self) -> None:
        if self.conn is None:
            return
        try:
            self.conn.rollback()
        except Exception:  # noqa: BLE001 - the connection is gone; the transaction went with it
            self._close()


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _quote_table(table: str) -> str:
    return ".".join(_quote(part) for part in table.split("."))


def _first_line(e: BaseException) -> str:
    text = str(e).strip()
    return text.splitlines()[0] if text else type(e).__name__


@dataclass(frozen=True)
class _Backend:
    placeholder: str
    types: dict[FieldType, str]
    errors: tuple[type[BaseException], ...]
    is_transient: Callable[[BaseException], bool]  # a lock or a lost connection: worth another attempt
    connect: Callable[[str], Any]
    table_columns: Callable[[Any, str], set[str] | None]
    display: Callable[[str], str]


def _backend(url: str) -> _Backend:
    scheme = urlsplit(url).scheme.lower()
    if scheme == "sqlite":
        return _sqlite()
    if scheme in ("postgresql", "postgres"):
        return _postgres()
    raise ConfigError(f"unsupported database URL scheme '{scheme}': use sqlite:/// or postgresql://")


def _sqlite() -> _Backend:
    def connect(url: str) -> sqlite3.Connection:
        path = _sqlite_path(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(path, timeout=10)

    def table_columns(conn: sqlite3.Connection, table: str) -> set[str] | None:
        schema, _, name = table.rpartition(".")
        prefix = f"{_quote(schema)}." if schema else ""
        pragma = f"PRAGMA {prefix}table_info({_quote(name)})"
        rows = conn.execute(pragma).fetchall()
        return {r[1].lower() for r in rows} if rows else None

    return _Backend(
        placeholder="?",
        types=_SQLITE_TYPES,
        errors=(sqlite3.Error,),
        is_transient=lambda e: isinstance(e, sqlite3.OperationalError)
        and any(w in str(e).lower() for w in ("locked", "busy", "disk i/o")),
        connect=connect,
        table_columns=table_columns,
        display=lambda url: f"sqlite:///{_sqlite_path(url)}",
    )


def _sqlite_path(url: str) -> Path:
    """`sqlite:////abs/file.db` -> /abs/file.db. Relative URLs were made absolute by the compiler; an URL from the
    environment that is still relative is taken from the working directory."""
    rest = url[len("sqlite:///") :] if url.lower().startswith("sqlite:///") else ""
    if not rest:
        raise ConfigError("a SQLite URL looks like sqlite:///path/to/file.db")
    return Path(rest if rest.startswith("/") else Path.cwd() / rest)


def _postgres() -> _Backend:
    try:
        import psycopg
    except ImportError:
        raise ConfigError(
            'Postgres needs the psycopg driver: pip install "pileorder[postgres]" '
            '(or uv tool install "pileorder[postgres]")'
        ) from None

    def connect(url: str) -> Any:
        return psycopg.connect(url, connect_timeout=10)

    def table_columns(conn: Any, table: str) -> set[str] | None:
        schema, _, name = table.rpartition(".")
        with conn.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = COALESCE(%s, current_schema()) AND table_name = %s",
                (schema or None, name),
            )
            found = {r[0].lower() for r in cur.fetchall()}
        conn.commit()
        return found or None

    return _Backend(
        placeholder="%s",
        types=_POSTGRES_TYPES,
        errors=(psycopg.Error,),
        is_transient=lambda e: isinstance(e, psycopg.OperationalError),
        connect=connect,
        table_columns=table_columns,
        display=_postgres_display,
    )


def _postgres_display(url: str) -> str:
    """The URL without user and password: safe to print."""
    u = urlsplit(url)
    host = u.hostname or "localhost"
    port = f":{u.port}" if u.port else ""
    return f"{u.scheme}://{host}{port}{u.path}"
