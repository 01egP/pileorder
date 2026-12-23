"""The database writer: SQLite always, Postgres when PILEORDER_TEST_PG_URL points at a database (see .env.example)."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pileorder.app import Pipeline
from pileorder.cli import app
from pileorder.errors import ConfigError, ExportError
from pileorder.export import db as dbmod
from pileorder.export.db import DbExporter
from pileorder.providers import FakeProvider

from .conftest import BASE_CONFIG, make_image

runner = CliRunner()

FAKE = BASE_CONFIG.replace("provider: openai", "provider: fake").replace("max_words: 6", "max_words: 1") + """
batching:
  chunk_size: 3
  concurrency: 2
"""


def _config(db_block: str) -> str:
    return FAKE + "output:\n  formats: [csv, db]\n  db:\n" + "".join(f"    {line}\n" for line in db_block.splitlines())


@pytest.fixture
def images(job_dir) -> list[str]:
    for i in range(7):
        make_image(job_dir / "data" / f"p{i}.png", (i * 30, 10, 10))
    return [f"p{i}.png" for i in range(7)]


@pytest.fixture
def run_pipeline(write_config, images):
    """Open a pipeline for a db block, scan, run with the fake (one unit fails), and yield it."""
    opened = []

    def _open(db_block: str, poison: tuple[str, ...] = ("p2.png",)) -> Pipeline:
        p = Pipeline.from_config(write_config(_config(db_block)))
        opened.append(p)
        p.scan()
        p.run(provider=FakeProvider(poison=poison))
        return p

    yield _open
    for p in opened:
        p.close()


def _rows(path: Path, table: str) -> dict[str, dict]:
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        return {r["id"]: dict(r) for r in conn.execute(f'SELECT * FROM "{table}"')}


# --- SQLite ---------------------------------------------------------------------------------------------------


def test_sqlite_table_is_created_with_done_units_only(run_pipeline, job_dir, images):
    p = run_pipeline("url: sqlite:///out/results.db\ntable: products")
    [line] = p.export(["db"])
    rows = _rows(job_dir / "out" / "results.db", "products")
    assert sorted(rows) == sorted(i for i in images if i != "p2.png")  # the failed unit is left out
    first = rows["p0.png"]
    assert first["status"] == "done" and first["category"] in ("Shoes", "Bags", "Hats")
    assert isinstance(json.loads(first["tags"]), list)  # lists as JSON arrays
    assert first["needs_review"] == 1 and json.loads(first["review_reasons"])  # the fake title is two words
    assert line.startswith("6 rows to table products in sqlite:///") and "1 failed units left out" in line


def test_second_export_updates_rows_instead_of_adding(run_pipeline, job_dir):
    p = run_pipeline("url: sqlite:///out/results.db\ntable: products")
    p.export(["db"])
    path = job_dir / "out" / "results.db"
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE products SET category = 'stale' WHERE id = 'p0.png'")
    p.export(["db"])
    rows = _rows(path, "products")
    assert len(rows) == 6 and rows["p0.png"]["category"] != "stale"


def test_mapping_writes_only_mapped_columns_into_an_existing_table(run_pipeline, job_dir):
    path = job_dir / "shop.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE items (sku TEXT PRIMARY KEY, cat TEXT, price REAL, title TEXT)")
        conn.execute("INSERT INTO items VALUES ('p0.png', 'old', 9.5, 'Old title')")
    p = run_pipeline(f"url: sqlite:///{path}\ntable: items\ncolumns: {{id: sku, category: cat}}")
    p.export(["db"])
    rows = {r["sku"]: r for r in _rows_by(path, "items", "sku")}
    assert len(rows) == 6
    # the mapped column is updated; the client's own columns are kept, unmapped fields are not written
    assert rows["p0.png"]["cat"] != "old" and rows["p0.png"]["price"] == 9.5 and rows["p0.png"]["title"] == "Old title"
    assert rows["p1.png"]["title"] is None


def _rows_by(path: Path, table: str, key: str) -> list[dict]:
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(f'SELECT * FROM "{table}" ORDER BY "{key}"')]


def test_existing_table_without_a_mapped_column_is_refused(run_pipeline, job_dir):
    path = job_dir / "shop.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE items (sku TEXT PRIMARY KEY)")
    p = run_pipeline(f"url: sqlite:///{path}\ntable: items\ncolumns: {{id: sku, category: cat}}")
    with pytest.raises(ExportError, match="has no columns cat"):
        p.export(["db"])


def test_id_column_without_a_unique_key_gets_a_hint(run_pipeline, job_dir):
    path = job_dir / "shop.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE items (sku TEXT, cat TEXT)")
    p = run_pipeline(f"url: sqlite:///{path}\ntable: items\ncolumns: {{id: sku, category: cat}}")
    with pytest.raises(ExportError, match="needs a primary key or a unique index"):
        p.export(["db"])


def test_create_table_off_needs_the_table(run_pipeline):
    p = run_pipeline("url: sqlite:///out/results.db\ntable: products\ncreate_table: false")
    with pytest.raises(ExportError, match="does not exist"):
        p.export(["db"])


def test_rows_go_in_batches(run_pipeline, job_dir, monkeypatch):
    sizes: list[int] = []
    real = dbmod._batches

    def spy(rows, size):
        for batch in real(rows, size):
            sizes.append(len(batch))
            yield batch

    monkeypatch.setattr(dbmod, "_batches", spy)
    p = run_pipeline("url: sqlite:///out/results.db\ntable: products\nbatch_size: 4")
    p.export(["db"])
    assert sizes == [4, 2]


class _LockedOnce:
    """A SQLite connection whose first `executemany` hits a lock, like a busy client database."""

    failures = 0

    def __init__(self, conn: sqlite3.Connection, fail_times: int) -> None:
        self._conn = conn
        self._fail_times = fail_times

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def cursor(self):
        outer = self
        cur = self._conn.cursor()

        class _Cursor:
            def executemany(self, sql, rows):
                if _LockedOnce.failures < outer._fail_times:
                    _LockedOnce.failures += 1
                    raise sqlite3.OperationalError("database is locked")
                return cur.executemany(sql, rows)

            def close(self):
                cur.close()

        return _Cursor()


def _locking_backend(monkeypatch, fail_times: int) -> list[float]:
    _LockedOnce.failures = 0
    real = dbmod._sqlite()
    from dataclasses import replace

    backend = replace(real, connect=lambda url: _LockedOnce(real.connect(url), fail_times))
    monkeypatch.setattr(dbmod, "_sqlite", lambda: backend)
    slept: list[float] = []
    monkeypatch.setattr(dbmod.time, "sleep", slept.append)
    return slept


def test_a_locked_batch_is_retried_on_a_fresh_connection(run_pipeline, job_dir, monkeypatch):
    p = run_pipeline("url: sqlite:///out/results.db\ntable: products\nbatch_size: 4")
    slept = _locking_backend(monkeypatch, fail_times=1)
    line = DbExporter(sleep=slept.append).export(p.store, p.spec)
    assert line.startswith("6 rows") and slept == [0.5]
    assert len(_rows(job_dir / "out" / "results.db", "products")) == 6


def test_retries_run_out_with_a_count_of_written_rows(run_pipeline, monkeypatch):
    p = run_pipeline("url: sqlite:///out/results.db\ntable: products\nbatch_size: 4\nmax_attempts: 2")
    slept = _locking_backend(monkeypatch, fail_times=99)
    with pytest.raises(ExportError, match=r"after 2 attempts: database is locked\. 0 rows were written"):
        DbExporter(sleep=slept.append).export(p.store, p.spec)


def test_wrong_sql_is_not_retried(run_pipeline, monkeypatch):
    p = run_pipeline("url: sqlite:///out/results.db\ntable: products")
    monkeypatch.setattr(dbmod._BatchWriter, "_upsert_sql", lambda self: "INSERT INTO nowhere VALUES (?)")
    slept: list[float] = []
    with pytest.raises(ExportError, match="no such table"):
        DbExporter(sleep=slept.append).export(p.store, p.spec)
    assert slept == []


# --- Config and URL -------------------------------------------------------------------------------------------


def test_relative_sqlite_url_is_resolved_from_the_config_folder(write_config, job_dir, images, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path.parent)
    with Pipeline.from_config(write_config(_config("url: sqlite:///out/results.db\ntable: t"))) as p:
        assert p.spec.output.db.url == "sqlite:///" + (job_dir / "out" / "results.db").resolve().as_posix()


def test_url_comes_from_the_environment_by_default(run_pipeline, job_dir, monkeypatch):
    monkeypatch.setenv("PILEORDER_DB_URL", f"sqlite:///{job_dir / 'env.db'}")
    p = run_pipeline("table: products")
    p.export(["db"])
    assert len(_rows(job_dir / "env.db", "products")) == 6


def test_missing_url_names_the_variable_before_writing_files(run_pipeline, monkeypatch):
    monkeypatch.delenv("CLIENT_DB", raising=False)
    p = run_pipeline("url_env: CLIENT_DB\ntable: products")
    with pytest.raises(ConfigError, match=r"set CLIENT_DB in \.env"):
        p.export(["csv", "db"])
    assert not (p.spec.output.dir / "results.csv").exists()


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ("url: postgresql://USER:PASSWORD@HOST/db\ntable: t", "holds a password"),
        ("url: sqlite:///a.db\nurl_env: X\ntable: t", "either `url` or `url_env`"),
        ("table: bad-name", "letters, digits and underscores"),
        ("table: t\ncolumns: {category: cat}", "map `id` too"),
        ("table: t\ncolumns: {id: sku, weight: w}", "unknown export columns weight"),
        ("table: t\ncolumns: {id: sku, title: x, color: X}", "same column: x"),
    ],
)
def test_bad_db_settings_fail_on_load(write_config, images, block, message):
    with pytest.raises(ConfigError, match=message):
        Pipeline.from_config(write_config(_config(block)))


def test_unsupported_scheme(run_pipeline, monkeypatch):
    monkeypatch.setenv("PILEORDER_DB_URL", "mysql://h/db")
    p = run_pipeline("table: products")
    with pytest.raises(ConfigError, match="unsupported database URL scheme 'mysql'"):
        p.export(["db"])


def test_cli_prints_where_the_rows_went(run_pipeline, job_dir):
    p = run_pipeline("url: sqlite:///out/results.db\ntable: products")
    p.close()
    result = runner.invoke(app, ["export", "-c", str(p.spec.config_path), "-f", "db"])
    assert result.exit_code == 0, result.output
    assert "Wrote 6 rows to table products in sqlite:///" in result.output


def test_postgres_display_hides_user_and_password():
    url = "postgresql://USER:PASSWORD@127.0.0.1:5433/shop"
    assert dbmod._postgres_display(url) == "postgresql://127.0.0.1:5433/shop"


# --- Postgres -------------------------------------------------------------------------------------------------


def _pg_url() -> str | None:
    """The test database URL: the environment first, then the repository's .env (only this one name is read)."""
    url = os.environ.get("PILEORDER_TEST_PG_URL")
    if url:
        return url
    env = Path(__file__).resolve().parents[1] / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "PILEORDER_TEST_PG_URL" and value.strip():
                return value.strip().strip("\"'")
    return None


@pytest.fixture
def pg():
    url = _pg_url()
    if not url:
        pytest.skip("PILEORDER_TEST_PG_URL is not set (docker compose up -d, see .env.example)")
    psycopg = pytest.importorskip("psycopg")
    try:
        conn = psycopg.connect(url, connect_timeout=3, autocommit=True)
    except psycopg.OperationalError:
        pytest.skip("the test Postgres is not running (docker compose up -d)")
    table = f"pileorder_test_{uuid.uuid4().hex[:8]}"
    yield url, table, conn
    conn.execute(f'DROP TABLE IF EXISTS "{table}"')
    conn.close()


def test_postgres_creates_the_table_and_upserts(run_pipeline, monkeypatch, pg):
    url, table, conn = pg
    monkeypatch.setenv("PILEORDER_DB_URL", url)
    p = run_pipeline(f"table: {table}\nbatch_size: 4")
    [line] = p.export(["db"])
    assert line.startswith(f"6 rows to table {table} in postgresql://127.0.0.1") and "@" not in line
    conn.execute(f"UPDATE \"{table}\" SET category = 'stale'")
    p.export(["db"])
    rows = conn.execute(f'SELECT id, category, tags, needs_review FROM "{table}" ORDER BY id').fetchall()
    assert len(rows) == 6 and all(r[1] != "stale" for r in rows)
    assert isinstance(rows[0][2], list) and rows[0][3] is True  # JSONB list, real boolean


def test_postgres_writes_into_an_existing_table_by_mapping(run_pipeline, monkeypatch, pg):
    url, table, conn = pg
    conn.execute(f'CREATE TABLE "{table}" (sku TEXT PRIMARY KEY, cat TEXT, tag_list TEXT, price NUMERIC)')
    conn.execute(f"INSERT INTO \"{table}\" VALUES ('p0.png', 'old', NULL, 12.50)")
    monkeypatch.setenv("PILEORDER_DB_URL", url)
    p = run_pipeline(f"table: {table}\ncolumns: {{id: sku, category: cat, tags: tag_list}}")
    p.export(["db"])
    _, cat, tags, price = conn.execute(f"SELECT * FROM \"{table}\" WHERE sku = 'p0.png'").fetchone()
    assert cat != "old" and json.loads(tags) and float(price) == 12.5


def test_postgres_unreachable_is_a_clean_error(run_pipeline, monkeypatch, pg):
    pytest.importorskip("psycopg")
    monkeypatch.setenv("PILEORDER_DB_URL", "postgresql://127.0.0.1:1/none")
    p = run_pipeline("table: t")
    with pytest.raises(ExportError, match=r"cannot connect to postgresql://127\.0\.0\.1:1/none"):
        p.export(["db"])
