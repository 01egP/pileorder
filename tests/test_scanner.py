from __future__ import annotations

import os

import pytest

from pileorder.adapters.images import ImagesAdapter
from pileorder.app import Pipeline
from pileorder.errors import ConfigError, NotYetAvailable
from pileorder.manifest import MISSING_REASON

from .conftest import BASE_CONFIG, make_image


@pytest.fixture
def pipeline(write_config):
    p = Pipeline.from_config(write_config())
    yield p
    p.close()


def test_manifest_has_scale_indexes(pipeline):
    assert {
        "idx_items_status",
        "idx_items_content_hash",
        "idx_items_duplicate_of",
        "idx_items_run_id",
    } <= pipeline.store.indexes()


def test_first_scan_finds_images_recursively_and_ignores_other_files(pipeline, job_dir):
    data = job_dir / "data"
    make_image(data / "a.jpg", "red")
    make_image(data / "shoes" / "b.PNG", "blue")
    make_image(data / "c.webp", "green")
    (data / "notes.txt").write_text("not an image")
    make_image(data / ".hidden" / "d.jpg", "white")

    report = pipeline.scan()
    assert (report.total, report.new, report.skipped) == (3, 3, 0)
    assert pipeline.status()["pending"] == 3
    assert pipeline.store.get_status("shoes/b.PNG")[0] == "pending"


def test_rescan_without_changes_does_not_rehash(pipeline, job_dir, monkeypatch):
    make_image(job_dir / "data" / "a.jpg")
    make_image(job_dir / "data" / "b.jpg", "blue")
    pipeline.scan()

    calls = []
    original = ImagesAdapter.fingerprint
    monkeypatch.setattr(ImagesAdapter, "fingerprint", lambda self, e: calls.append(e.id) or original(self, e))
    report = pipeline.scan()
    assert (report.unchanged, report.new, report.changed) == (2, 0, 0)
    assert calls == []


def test_touched_file_with_same_content_keeps_its_state(pipeline, job_dir):
    path = make_image(job_dir / "data" / "a.jpg")
    pipeline.scan()
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    report = pipeline.scan()
    assert (report.unchanged, report.changed) == (1, 0)


def test_changed_content_resets_unit_to_pending(pipeline, job_dir):
    path = make_image(job_dir / "data" / "a.jpg", "red")
    pipeline.scan()
    pipeline.store._conn.execute("UPDATE items SET status = 'done', result_json = '{}' WHERE id = 'a.jpg'")
    pipeline.store._conn.commit()

    make_image(path, "blue", size=(40, 30))
    report = pipeline.scan()
    assert report.changed == 1
    assert pipeline.store.get_status("a.jpg")[0] == "pending"


def test_unreadable_and_oversized_files_are_skipped_with_reasons(write_config, job_dir):
    data = job_dir / "data"
    make_image(data / "ok.jpg")
    (data / "broken.jpg").write_bytes(b"this is not a jpeg")
    (data / "empty.png").write_bytes(b"")
    make_image(data / "big.png", size=(800, 800), mode="RGB")
    text = BASE_CONFIG.replace("  path: ./data", "  path: ./data\n  max_file_mb: 0.001")
    with Pipeline.from_config(write_config(text)) as p:
        report = p.scan()
        assert report.total == 1
        assert report.skipped == 3
        assert p.store.get_status("broken.jpg")[:2] == ("skipped", "not a readable image")
        assert p.store.get_status("empty.png")[1] == "empty file"
        assert p.store.get_status("big.png")[1] == "larger than 0.001 MB"
        assert p.store.skipped_reasons()["not a readable image"] == 1


def test_fixed_file_comes_back_as_pending(pipeline, job_dir):
    path = job_dir / "data" / "a.jpg"
    path.write_bytes(b"junk")
    pipeline.scan()
    assert pipeline.store.get_status("a.jpg")[0] == "skipped"
    make_image(path)
    report = pipeline.scan()
    assert report.changed == 1
    assert pipeline.store.get_status("a.jpg")[0] == "pending"


def test_deleted_file_is_marked_missing_once(pipeline, job_dir):
    path = make_image(job_dir / "data" / "a.jpg")
    make_image(job_dir / "data" / "b.jpg", "blue")
    pipeline.scan()
    path.unlink()
    assert pipeline.scan().missing == 1
    assert pipeline.store.get_status("a.jpg")[:2] == ("skipped", MISSING_REASON)
    assert pipeline.scan().missing == 0


def test_duplicates_point_to_one_canonical_unit(pipeline, job_dir):
    data = job_dir / "data"
    make_image(data / "b.jpg", "red")
    make_image(data / "a.jpg", "red")  # same bytes as b.jpg
    make_image(data / "z" / "c.jpg", "red")
    make_image(data / "d.jpg", "blue")
    report = pipeline.scan()
    assert report.duplicates == 2
    assert pipeline.store.get_status("b.jpg")[2] == "a.jpg"
    assert pipeline.store.get_status("z/c.jpg")[2] == "a.jpg"
    assert pipeline.store.get_status("a.jpg")[2] is None

    (data / "a.jpg").unlink()
    report = pipeline.scan()
    assert report.duplicates == 1
    assert pipeline.store.get_status("z/c.jpg")[2] == "b.jpg"


def test_missing_input_folder_is_a_config_error(write_config):
    text = BASE_CONFIG.replace("  path: ./data", "  path: ./nope")
    with Pipeline.from_config(write_config(text)) as p, pytest.raises(ConfigError, match="not a folder"):
        p.scan()


@pytest.mark.parametrize(
    ("old", "new", "milestone"),
    [
        ("  path: ./data", "  adapter: csv\n  path: ./data", "M2"),
        ("  provider: openai", "  provider: anthropic", "later"),
    ],
)
def test_planned_plugs_fail_fast_at_load(write_config, old, new, milestone):
    with pytest.raises(NotYetAvailable, match=milestone):
        Pipeline.from_config(write_config(BASE_CONFIG.replace(old, new)))


def test_planned_export_format_fails_fast(write_config):
    with pytest.raises(NotYetAvailable, match="M2"):
        Pipeline.from_config(write_config(BASE_CONFIG + "output:\n  formats: [csv, db]\n"))


def test_unknown_adapter(write_config):
    with pytest.raises(ConfigError, match="unknown input adapter 'xls'"):
        Pipeline.from_config(write_config(BASE_CONFIG.replace("  path: ./data", "  adapter: xls\n  path: ./data")))
