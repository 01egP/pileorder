"""M2: several photos per unit (`group_by`), the path as a hint (`path_hint`) and fields from the path."""

from __future__ import annotations

import os

import pytest

from pileorder.adapters.images import ImagesAdapter
from pileorder.app import Pipeline
from pileorder.engine.prompt import build_system_prompt
from pileorder.models import ChunkRequest, ImagePart, ProviderResponse, TextPart
from pileorder.providers import FakeProvider

from .conftest import BASE_CONFIG, make_image


class RecordingProvider(FakeProvider):
    """The fake provider that also keeps every request, to look at what the model would see."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[ChunkRequest] = []

    async def send(self, request: ChunkRequest) -> ProviderResponse:
        self.requests.append(request)
        return await super().send(request)

    def parts(self) -> dict[str, tuple]:
        """Unit id -> its parts as sent (without the `Unit id:` line)."""
        out = {}
        for r in self.requests:
            for payload in r.payloads:
                out[r.short_ids[payload.unit_id]] = payload.parts[1:]
        return out


def config(**input_options: str) -> str:
    extra = "".join(f"  {k}: {v}\n" for k, v in input_options.items())
    return BASE_CONFIG.replace("  path: ./data\n", "  path: ./data\n" + extra)


@pytest.fixture
def make_pipeline(write_config):
    opened: list[Pipeline] = []

    def _make(text: str) -> Pipeline:
        p = Pipeline.from_config(write_config(text))
        opened.append(p)
        return p

    yield _make
    for p in opened:
        p.close()


def _sources(pipeline: Pipeline, unit_id: str) -> list[str]:
    [unit] = pipeline.store.units([unit_id])
    return [s.name for s in unit.sources]


# --- group_by: folder ---------------------------------------------------------------------------------------


def test_folder_groups_each_folder_and_skips_files_at_the_root(make_pipeline, job_dir):
    data = job_dir / "data"
    make_image(data / "boot-1" / "front.jpg", "red")
    make_image(data / "boot-1" / "back.jpg", "blue")
    make_image(data / "bags" / "tote" / "a.png", "green")
    make_image(data / "loose.jpg", "white")
    p = make_pipeline(config(group_by="folder"))

    report = p.scan()
    assert (report.total, report.files, report.skipped) == (2, 3, 1)
    assert report.skipped_reasons == {"not in a subfolder (group_by: folder)": 1}
    assert _sources(p, "boot-1") == ["back.jpg", "front.jpg"]  # stable order: by name
    assert _sources(p, "bags/tote") == ["a.png"]
    assert "(3 files)" in report.summary()


def test_folder_keeps_a_folders_own_files_apart_from_its_subfolders(make_pipeline, job_dir):
    data = job_dir / "data"
    make_image(data / "a" / "1.jpg", "red")
    make_image(data / "a" / "b" / "2.jpg", "blue")
    make_image(data / "a" / "c.jpg", "green")  # sorts after the subfolder `b`, still belongs to `a`
    p = make_pipeline(config(group_by="folder"))

    p.scan()
    assert _sources(p, "a") == ["1.jpg", "c.jpg"]
    assert _sources(p, "a/b") == ["2.jpg"]


# --- group_by: regex ----------------------------------------------------------------------------------------


def test_regex_groups_by_key_across_folders_and_skips_names_that_do_not_match(make_pipeline, job_dir):
    data = job_dir / "data"
    make_image(data / "SKU-1_1.jpg", "red")
    make_image(data / "more" / "SKU-1_2.jpg", "blue")
    make_image(data / "SKU-2_1.jpg", "green")
    make_image(data / "readme-photo.jpg", "white")
    p = make_pipeline(config(group_by="regex", group_regex=r"'^(?P<key>SKU-\d+)_\d+'"))

    report = p.scan()
    assert report.total == 2 and report.skipped == 1
    assert p.store.get_status("readme-photo.jpg")[:2] == ("skipped", "file name does not match group_regex")
    assert _sources(p, "SKU-1") == ["SKU-1_1.jpg", "SKU-1_2.jpg"]
    assert _sources(p, "SKU-2") == ["SKU-2_1.jpg"]


# --- members: limit, bad files, cache -----------------------------------------------------------------------


def test_max_images_per_unit_keeps_the_first_photos_and_reports_the_rest(make_pipeline, job_dir):
    for i in range(5):
        make_image(job_dir / "data" / "p" / f"{i}.jpg", (i * 40, 0, 0))
    p = make_pipeline(config(group_by="folder", max_images_per_unit="2"))

    report = p.scan()
    assert _sources(p, "p") == ["0.jpg", "1.jpg"]
    assert report.dropped_files == {"over max_images_per_unit (2)": 3}
    assert "files left out of their unit — over max_images_per_unit (2): 3 (e.g. p: 2.jpg" in report.summary()


def test_an_oversized_photo_is_left_out_and_a_group_with_none_left_is_skipped(make_pipeline, job_dir):
    data = job_dir / "data"
    make_image(data / "ok" / "small.jpg")
    (data / "ok" / "huge.jpg").write_bytes(b"x" * 2048)
    (data / "bad" / "huge.jpg").parent.mkdir()
    (data / "bad" / "huge.jpg").write_bytes(b"x" * 2048)
    p = make_pipeline(config(group_by="folder", max_file_mb="0.001"))

    report = p.scan()
    assert _sources(p, "ok") == ["small.jpg"]
    assert report.dropped_files == {"larger than 0.001 MB": 1}
    assert p.store.get_status("bad")[:2] == ("skipped", "no usable photo in the group")


def test_a_broken_photo_skips_its_group_and_names_the_file(make_pipeline, job_dir):
    make_image(job_dir / "data" / "g" / "a.jpg")
    (job_dir / "data" / "g" / "b.jpg").write_bytes(b"not an image")
    p = make_pipeline(config(group_by="folder"))

    p.scan()
    assert p.store.get_status("g")[:2] == ("skipped", "b.jpg: not a readable image")


def test_adding_a_photo_changes_the_unit_and_an_unchanged_group_is_not_rehashed(make_pipeline, job_dir, monkeypatch):
    make_image(job_dir / "data" / "g" / "a.jpg", "red")
    make_image(job_dir / "data" / "h" / "a.jpg", "blue")
    p = make_pipeline(config(group_by="folder"))
    p.scan()
    before = p.store.item("g")

    calls: list[str] = []
    original = ImagesAdapter.fingerprint
    monkeypatch.setattr(ImagesAdapter, "fingerprint", lambda self, e: calls.append(e.id) or original(self, e))
    assert p.scan().unchanged == 2 and calls == []

    make_image(job_dir / "data" / "g" / "b.jpg", "green")
    report = p.scan()
    assert (report.changed, report.unchanged) == (1, 1) and calls == ["g"]
    assert _sources(p, "g") == ["a.jpg", "b.jpg"]
    assert before.status == "pending"


def test_removing_a_photo_sends_a_done_unit_back_to_pending(make_pipeline, job_dir):
    make_image(job_dir / "data" / "g" / "a.jpg", "red")
    extra = make_image(job_dir / "data" / "g" / "b.jpg", "blue")
    p = make_pipeline(config(group_by="folder"))
    p.scan()
    p.run(provider=FakeProvider())
    assert p.store.get_status("g")[0] == "done"

    os.remove(extra)
    assert p.scan().changed == 1
    assert p.store.get_status("g")[0] == "pending"


def test_group_hash_does_not_depend_on_file_order_names(make_pipeline, job_dir):
    make_image(job_dir / "data" / "x" / "1.jpg", "red")
    make_image(job_dir / "data" / "x" / "2.jpg", "blue")
    make_image(job_dir / "data" / "y" / "b.jpg", "red")
    make_image(job_dir / "data" / "y" / "a.jpg", "blue")
    p = make_pipeline(config(group_by="folder"))

    assert p.scan().duplicates == 1  # same photos, other names: processed once
    assert p.store.get_status("y")[2] == "x"


# --- what the model gets --------------------------------------------------------------------------------------


def test_a_grouped_unit_sends_all_its_photos_and_the_prompt_says_they_are_one_item(make_pipeline, job_dir):
    for i in range(3):
        make_image(job_dir / "data" / "g" / f"{i}.jpg", (i * 60, 0, 0))
    p = make_pipeline(config(group_by="folder"))
    p.scan()
    provider = RecordingProvider()

    result = p.run(provider=provider)
    assert result.done == 1
    parts = provider.parts()["g"]
    assert len(parts) == 3 and all(isinstance(x, ImagePart) for x in parts)
    assert "show the same single item" in build_system_prompt(p.spec)
    assert "show the same single item" not in build_system_prompt(make_pipeline(BASE_CONFIG).spec)


def test_requests_are_cut_by_the_image_cap(make_pipeline, job_dir):
    for g in range(4):
        for i in range(5):
            make_image(job_dir / "data" / f"g{g}" / f"{i}.jpg", (g * 50, i * 40, 0))
    text = config(group_by="folder") + "batching:\n  chunk_size: 6\n  max_images_per_request: 12\n"
    p = make_pipeline(text)
    p.scan()

    plan = p.planner().full(p.spec.semantic_hash)
    assert [len(c) for c in plan.chunks] == [2, 2]  # 6 units allowed, but 5 + 5 photos fill the 12-image cap


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"path_hint": "parents"}, "Path: Shoes/Running"),
        ({"path_hint": "parents", "path_hint_depth": "1"}, "Path: Running"),
        ({"path_hint": "relative_path"}, "Path: Shoes/Running/a.jpg"),
    ],
)
def test_path_hint_goes_before_the_photos(make_pipeline, job_dir, options, expected):
    make_image(job_dir / "data" / "Shoes" / "Running" / "a.jpg")
    make_image(job_dir / "data" / "top.jpg", "blue")
    p = make_pipeline(config(**options))
    p.scan()
    provider = RecordingProvider()

    p.run(provider=provider)
    parts = provider.parts()
    assert parts["Shoes/Running/a.jpg"][0] == TextPart(expected)
    assert isinstance(parts["Shoes/Running/a.jpg"][1], ImagePart)
    top = parts["top.jpg"]
    if options["path_hint"] == "parents":
        assert isinstance(top[0], ImagePart)  # at the root there is no folder to hint at
    else:
        assert top[0] == TextPart("Path: top.jpg")
    assert "Treat it as a hint only" in build_system_prompt(p.spec)


def test_no_path_line_by_default(make_pipeline, job_dir):
    make_image(job_dir / "data" / "Shoes" / "a.jpg")
    p = make_pipeline(BASE_CONFIG)
    p.scan()
    provider = RecordingProvider()

    p.run(provider=provider)
    assert all(isinstance(x, ImagePart) for x in provider.parts()["Shoes/a.jpg"])
    assert "Path:" not in build_system_prompt(p.spec)


# --- path_fields ------------------------------------------------------------------------------------------


PATH_FIELDS = (
    BASE_CONFIG.replace(
        "  path: ./data\n",
        "  path: ./data\n  path_fields:\n"
        "    - {field: brand, regex: '^[^/]+/(?P<value>[^/]+)/'}\n"
        "    - {field: category, regex: '^(?P<value>[^/]+)/'}\n",
    )
    + "  - name: brand\n    type: string\n    required: true\n"
    + "examples:\n  - input_hint: a red hat\n    output: {title: Red hat, brand: Acme, color: red}\n"
)


def test_path_fields_are_filled_from_the_path_and_left_out_of_the_model_schema(make_pipeline, job_dir):
    make_image(job_dir / "data" / "shoes" / "Acme" / "a.jpg", "red")
    make_image(job_dir / "data" / "Hats" / "b.jpg", "blue")  # no brand folder: the regex does not match
    p = make_pipeline(PATH_FIELDS)
    p.scan()
    provider = RecordingProvider()

    p.run(provider=provider)
    item = provider.requests[0].response_schema["properties"]["items"]["items"]
    assert "brand" not in item["properties"] and "category" not in item["properties"]
    prompt = build_system_prompt(p.spec)
    assert "- brand" not in prompt and "- category" not in prompt
    assert '"brand"' not in prompt  # stripped from the few-shot example too

    a = p.store.item("shoes/Acme/a.jpg")
    assert a.result["brand"] == "Acme" and a.result["category"] == "Shoes"  # enum: the list's spelling
    assert not a.needs_review
    b = p.store.item("Hats/b.jpg")
    assert b.result["brand"] is None and b.result["category"] == "Hats"
    assert b.needs_review and [f["field"] for f in b.check_failures] == ["brand"]


def test_a_path_value_outside_the_enum_list_goes_to_review(make_pipeline, job_dir):
    make_image(job_dir / "data" / "Gloves" / "Acme" / "a.jpg")
    p = make_pipeline(PATH_FIELDS)
    p.scan()

    p.run(provider=FakeProvider())
    item = p.store.item("Gloves/Acme/a.jpg")
    assert item.result["category"] == "Gloves"
    assert item.needs_review and item.check_failures[0]["field"] == "category"


def test_equal_photos_are_not_shared_when_the_path_matters(make_pipeline, job_dir):
    make_image(job_dir / "data" / "Shoes" / "Acme" / "a.jpg", "red")
    make_image(job_dir / "data" / "Bags" / "Zed" / "a.jpg", "red")
    plain = make_pipeline(BASE_CONFIG)
    assert plain.scan().duplicates == 1
    plain.close()

    p = make_pipeline(PATH_FIELDS)
    assert p.scan().duplicates == 0
    p.run(provider=FakeProvider())
    assert p.store.item("Shoes/Acme/a.jpg").result["brand"] == "Acme"
    assert p.store.item("Bags/Zed/a.jpg").result["brand"] == "Zed"


def test_links_from_an_older_scan_are_dropped_once_the_path_matters(make_pipeline, job_dir):
    make_image(job_dir / "data" / "Shoes" / "Acme" / "a.jpg", "red")
    make_image(job_dir / "data" / "Bags" / "Zed" / "a.jpg", "red")
    plain = make_pipeline(BASE_CONFIG)
    plain.scan()
    plain.close()

    p = make_pipeline(PATH_FIELDS)  # no new scan
    provider = FakeProvider()
    p.run(provider=provider)
    assert sorted(i for call in provider.calls for i in call) == ["Bags/Zed/a.jpg", "Shoes/Acme/a.jpg"]


def test_grouping_and_path_settings_change_the_config_hash(make_pipeline):
    base = make_pipeline(BASE_CONFIG).spec.semantic_hash
    assert make_pipeline(config(group_by="folder")).spec.semantic_hash != base
    assert make_pipeline(config(path_hint="parents")).spec.semantic_hash != base
    same_fields = BASE_CONFIG + "  - name: brand\n    type: string\n    required: true\n"
    assert make_pipeline(PATH_FIELDS).spec.semantic_hash != make_pipeline(same_fields).spec.semantic_hash
