"""Deliveries (`export --new`): only what changed since the last delivery, in a folder of its own."""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pileorder.app import Pipeline
from pileorder.cli import app
from pileorder.errors import ExportError, ManifestError
from pileorder.export import EXPORTERS
from pileorder.manifest import ManifestStore
from pileorder.manifest.store import SCHEMA_VERSION
from pileorder.providers import FakeProvider

from .conftest import BASE_CONFIG, make_image

runner = CliRunner()

CONFIG = BASE_CONFIG.replace("provider: openai", "provider: fake") + """
batching:
  chunk_size: 3
  concurrency: 2
output:
  formats: [csv, review]
"""
V1_SCHEMA = Path(__file__).parent / "data" / "manifest_schema_v1.sql"


@pytest.fixture
def images(job_dir) -> list[str]:
    for i in range(7):
        make_image(job_dir / "data" / f"p{i}.png", (i * 30, 10, 10))
    return [f"p{i}.png" for i in range(7)]


@pytest.fixture
def pipeline(write_config, images):
    with Pipeline.from_config(write_config(CONFIG)) as p:
        p.scan()
        yield p


def _csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _ids(path: Path) -> list[str]:
    return [r["id"] for r in _csv(path)]


def _deliveries(p: Pipeline) -> list[str]:
    root = p.spec.output.dir / "deliveries"
    return sorted(d.name for d in root.iterdir()) if root.exists() else []


# --- the client's scenario ---------------------------------------------------------------------------------


def test_second_delivery_carries_exactly_the_new_changed_and_removed_units(pipeline, images, job_dir):
    pipeline.run(provider=FakeProvider())
    first = pipeline.deliver()
    assert first is not None and (first.id, first.units, first.removed) == (1, 7, 0)
    assert first.dir.name.startswith("001-")
    assert _ids(first.dir / "results.csv") == sorted(images)
    assert {p.name for p in first.dir.iterdir()} == {"results.csv", "review.csv"}
    assert pipeline.undelivered() == (0, 0)

    data = job_dir / "data"
    make_image(data / "n1.png", "blue")
    make_image(data / "n2.png", "green")
    make_image(data / "p1.png", "yellow")  # changed content
    (data / "p2.png").unlink()  # gone
    scan = pipeline.scan()
    assert (scan.new, scan.changed, scan.missing) == (2, 1, 1)

    provider = FakeProvider()
    result = pipeline.run(provider=provider)
    assert result.done == 3  # N new + 1 changed, nothing else is sent again
    second = pipeline.deliver()
    assert second is not None and (second.id, second.units, second.removed) == (2, 3, 1)
    assert _ids(second.dir / "results.csv") == ["n1.png", "n2.png", "p1.png"]
    [removed] = _csv(second.dir / "removed.csv")
    assert (removed["id"], removed["source"], removed["reason"]) == ("p2.png", "p2.png", "no longer found on disk")

    # The full export is untouched: the whole current pile, gone units left out.
    [path, _] = pipeline.export()
    assert len(_ids(path)) == 8 and "p2.png" not in _ids(path)
    assert _deliveries(pipeline) == [first.dir.name, second.dir.name]


def test_nothing_new_writes_no_folder(pipeline):
    pipeline.run(provider=FakeProvider())
    assert pipeline.deliver() is not None
    assert pipeline.deliver() is None
    pipeline.scan()  # nothing changed on disk
    assert pipeline.deliver() is None
    assert len(_deliveries(pipeline)) == 1


def test_sample_results_wait_until_the_full_run_adopts_them(pipeline):
    pipeline.sample(3, provider=FakeProvider())
    assert pipeline.undelivered() == (0, 0)
    assert pipeline.deliver() is None
    provider = FakeProvider()
    pipeline.run(provider=provider)
    assert sum(len(c) for c in provider.calls) == 4  # the sample's three are adopted, not paid twice
    delivered = pipeline.deliver()
    assert delivered is not None and delivered.units == 7


def test_failed_units_are_delivered_and_again_after_a_successful_retry(pipeline):
    pipeline.run(provider=FakeProvider(poison={"p3.png"}))
    first = pipeline.deliver()
    rows = {r["id"]: r for r in _csv(first.dir / "results.csv")}
    assert rows["p3.png"]["status"] == "failed" and len(rows) == 7
    assert [r["id"] for r in _csv(first.dir / "review.csv")] == ["p3.png"]

    pipeline.run(retry_failed=True, provider=FakeProvider())
    second = pipeline.deliver()
    [row] = _csv(second.dir / "results.csv")
    assert (row["id"], row["status"]) == ("p3.png", "done")


def test_force_rerun_after_a_config_change_delivers_everything_again(write_config, images):
    with Pipeline.from_config(write_config(CONFIG)) as p:
        p.scan()
        p.run(provider=FakeProvider())
        p.deliver()
    changed = CONFIG.replace("Label each photo.", "Label each product photo.")
    with Pipeline.from_config(write_config(changed)) as p:
        p.run(force=True, provider=FakeProvider())
        assert p.deliver().units == 7


def test_a_unit_never_delivered_is_not_reported_as_removed(pipeline, job_dir):
    pipeline.run(provider=FakeProvider())
    (job_dir / "data" / "p4.png").unlink()  # processed, never delivered, then gone
    pipeline.scan()
    delivered = pipeline.deliver()
    assert delivered.units == 6 and delivered.removed == 0
    assert not (delivered.dir / "removed.csv").exists()


def test_removal_is_reported_once(pipeline, job_dir):
    pipeline.run(provider=FakeProvider())
    pipeline.deliver()
    (job_dir / "data" / "p4.png").unlink()
    pipeline.scan()
    assert pipeline.deliver().removed == 1
    pipeline.scan()  # still gone: not news any more
    assert pipeline.deliver() is None


def test_a_delivered_unit_that_becomes_unreadable_is_reported_with_the_reason(pipeline, job_dir):
    pipeline.run(provider=FakeProvider())
    pipeline.deliver()
    (job_dir / "data" / "p5.png").write_bytes(b"not an image")
    pipeline.scan()
    delivered = pipeline.deliver()
    [removed] = _csv(delivered.dir / "removed.csv")
    assert removed["id"] == "p5.png" and removed["reason"] != "no longer found on disk"


def test_a_returning_file_is_delivered_as_a_result_again(pipeline, job_dir):
    pipeline.run(provider=FakeProvider())
    pipeline.deliver()
    path = job_dir / "data" / "p6.png"
    content = path.read_bytes()
    path.unlink()
    pipeline.scan()
    pipeline.deliver()
    path.write_bytes(content)
    pipeline.scan()
    pipeline.run(provider=FakeProvider())
    third = pipeline.deliver()
    assert (third.units, third.removed) == (1, 0)
    assert _ids(third.dir / "results.csv") == ["p6.png"]


# --- safety: a unit is never marked delivered without being in the files --------------------------------------


class _Broken:
    format = "csv"

    def export(self, store, spec, *, out_dir=None, selection=None):
        raise OSError("disk full")


def test_a_failed_write_marks_nothing_and_leaves_no_folder(pipeline, monkeypatch):
    pipeline.run(provider=FakeProvider())
    monkeypatch.setattr(EXPORTERS, "create", lambda name: _Broken())
    with pytest.raises(OSError):
        pipeline.deliver()
    assert pipeline.undelivered() == (7, 0)
    assert pipeline.last_delivery() is None
    root = pipeline.spec.output.dir / "deliveries"
    assert list(root.iterdir()) == []  # the temporary folder is cleaned up too
    monkeypatch.undo()
    assert pipeline.deliver().id == 1  # simply repeated


def test_a_run_writing_meanwhile_makes_the_delivery_roll_back(pipeline):
    pipeline.run(provider=FakeProvider())
    other = sqlite3.connect(pipeline.store.path)
    with pytest.raises(ManifestError, match="changed while exporting"):
        with pipeline.store.delivery(["csv"]) as draft:
            assert draft.units == 7
            other.execute("UPDATE items SET updated_at = 'now' WHERE id = 'p0.png'")
            other.commit()
    other.close()
    assert pipeline.undelivered() == (7, 0)
    assert pipeline.last_delivery() is None


def test_a_refused_delivery_removes_its_folder(pipeline, monkeypatch):
    pipeline.run(provider=FakeProvider())
    real = EXPORTERS.create

    class _Racing:
        format = "csv"

        def export(self, store, spec, *, out_dir=None, selection=None):
            path = real("csv").export(store, spec, out_dir=out_dir, selection=selection)
            other = sqlite3.connect(store.path)
            other.execute("UPDATE items SET updated_at = 'now' WHERE id = 'p0.png'")
            other.commit()
            other.close()
            return path

    monkeypatch.setattr(EXPORTERS, "create", lambda name: _Racing())
    with pytest.raises(ManifestError):
        pipeline.deliver(["csv"])
    assert _deliveries(pipeline) == []


def test_an_existing_folder_with_the_same_number_is_not_overwritten(pipeline):
    pipeline.run(provider=FakeProvider())
    first = pipeline.deliver()
    pipeline.store._conn.execute("DELETE FROM deliveries")  # as if the manifest was reset
    pipeline.store._conn.execute("UPDATE items SET to_deliver = 1")
    pipeline.store._conn.commit()
    (first.dir / "results.csv").write_text("client's copy", encoding="utf-8")
    with pytest.raises(ExportError, match="already exists"):
        pipeline.deliver()
    assert (first.dir / "results.csv").read_text(encoding="utf-8") == "client's copy"
    assert pipeline.undelivered() == (7, 0)


# --- rebuilding a lost delivery ---------------------------------------------------------------------------


def test_a_lost_delivery_folder_is_written_again_without_changing_the_marks(pipeline, job_dir):
    pipeline.run(provider=FakeProvider())
    first = pipeline.deliver()
    original = (first.dir / "results.csv").read_text(encoding="utf-8")
    for f in first.dir.iterdir():
        f.unlink()
    first.dir.rmdir()

    again = pipeline.redeliver(1)
    assert again.rebuilt and again.dir == first.dir
    assert (again.dir / "results.csv").read_text(encoding="utf-8") == original
    assert pipeline.undelivered() == (0, 0)
    with pytest.raises(ExportError, match="exists"):
        pipeline.redeliver(1)


def test_rebuild_leaves_out_units_changed_since(pipeline, job_dir):
    pipeline.run(provider=FakeProvider())
    first = pipeline.deliver()
    make_image(job_dir / "data" / "p1.png", "yellow")
    pipeline.scan()
    pipeline.run(provider=FakeProvider())  # p1 has news for delivery 2, not delivered yet
    for f in first.dir.iterdir():
        f.unlink()
    first.dir.rmdir()
    again = pipeline.redeliver(1)
    assert "p1.png" not in _ids(again.dir / "results.csv")


def test_rebuild_of_an_unknown_delivery_names_the_last_one(pipeline):
    with pytest.raises(ExportError, match="none yet"):
        pipeline.redeliver(1)
    pipeline.run(provider=FakeProvider())
    pipeline.deliver()
    with pytest.raises(ExportError, match="last one is 1"):
        pipeline.redeliver(5)


# --- manifest schema 1 -> 2 ----------------------------------------------------------------------------------


def _v1_manifest(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(V1_SCHEMA.read_text(encoding="utf-8"))
    conn.execute("INSERT INTO schema_version(version) VALUES (1)")
    rows = [("a", "done"), ("b", "failed"), ("c", "pending"), ("d", "skipped")]
    conn.executemany(
        "INSERT INTO items (id, source, kind, status, run_mode, updated_at) VALUES (?, '[\"x\"]', 'image', ?, "
        "'full', '2026-12-01T00:00:00+00:00')",
        rows,
    )
    conn.commit()
    conn.close()


def test_a_version_1_manifest_is_upgraded_and_everything_processed_counts_as_not_delivered(tmp_path):
    path = tmp_path / "manifest.sqlite"
    _v1_manifest(path)
    with ManifestStore.open(path) as store:
        assert store.undelivered() == (2, 0)  # done and failed; a skipped unit was never the client's
        assert store.get_status("a") == ("done", None, None)
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == SCHEMA_VERSION
    columns = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"delivered_in", "to_deliver"} <= columns
    conn.close()
    with ManifestStore.open(path) as store:  # opening again changes nothing
        assert store.undelivered() == (2, 0)


def test_a_failed_upgrade_leaves_the_version_1_manifest_as_it_was(tmp_path):
    path = tmp_path / "manifest.sqlite"
    _v1_manifest(path)
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE items ADD COLUMN to_deliver INTEGER")  # the second ALTER of the upgrade fails
    conn.commit()
    conn.close()
    with pytest.raises(ManifestError):
        ManifestStore.open(path)
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 1
    columns = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert "delivered_in" not in columns  # the first ALTER was rolled back too
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'deliveries'").fetchone() is None
    conn.close()


def test_a_newer_manifest_is_refused(tmp_path):
    path = tmp_path / "manifest.sqlite"
    ManifestStore.open(path).close()
    conn = sqlite3.connect(path)
    conn.execute("UPDATE schema_version SET version = ?", (SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()
    with pytest.raises(ManifestError, match="newer pileorder"):
        ManifestStore.open(path)


# --- CLI -----------------------------------------------------------------------------------------------------


def test_cli_export_new_status_and_rebuild(write_config, images, job_dir):
    config = str(write_config(CONFIG))
    assert runner.invoke(app, ["scan", "-c", config]).exit_code == 0
    assert runner.invoke(app, ["run", "-c", config]).exit_code == 0

    status = runner.invoke(app, ["status", "-c", config])
    assert "last run: #1 full" in status.output
    assert "not delivered yet: 7 results (pileorder export --new)" in status.output

    out = runner.invoke(app, ["export", "-c", config, "--new"])
    assert out.exit_code == 0, out.output
    assert "Wrote delivery 1: 7 results, 0 removed" in out.output and "results.csv" in out.output

    again = runner.invoke(app, ["export", "-c", config, "--new"])
    assert again.exit_code == 0 and "Nothing new since delivery 1" in again.output
    status = runner.invoke(app, ["status", "-c", config])
    assert "not delivered yet since delivery 1: 0 results" in status.output

    (job_dir / "data" / "p0.png").unlink()
    runner.invoke(app, ["scan", "-c", config])
    out = runner.invoke(app, ["export", "-c", config, "--new", "-f", "csv"])
    assert "removed.csv" in out.output and "1 units left the pile" in out.output

    lost = runner.invoke(app, ["export", "-c", config, "--delivery", "1"])
    assert lost.exit_code != 0 and "exists" in lost.output
    both = runner.invoke(app, ["export", "-c", config, "--new", "--delivery", "1"])
    assert both.exit_code != 0


def test_a_duplicate_found_later_is_delivered_with_its_copied_result(pipeline, job_dir):
    pipeline.run(provider=FakeProvider())
    pipeline.deliver()
    (job_dir / "data" / "z_copy.png").write_bytes((job_dir / "data" / "p0.png").read_bytes())
    pipeline.scan()
    provider = FakeProvider()
    pipeline.run(provider=provider)
    assert provider.calls == []  # processed once, the copy takes the canonical result
    delivered = pipeline.deliver()
    assert _ids(delivered.dir / "results.csv") == ["z_copy.png"]


def test_db_delivery_writes_only_the_new_rows(write_config, images, job_dir):
    config = CONFIG.replace("formats: [csv, review]", "formats: [csv, db]\n  db:\n    url: sqlite:///out/results.db\n    table: products")
    with Pipeline.from_config(write_config(config)) as p:
        p.scan()
        p.run(provider=FakeProvider())
        first = p.deliver()
        assert "7 rows to table products" in first.outputs[1]
        make_image(job_dir / "data" / "n1.png", "blue")
        p.scan()
        p.run(provider=FakeProvider())
        second = p.deliver()
        assert "1 rows to table products" in second.outputs[1]
    conn = sqlite3.connect(job_dir / "out" / "results.db")
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 8
    conn.close()
