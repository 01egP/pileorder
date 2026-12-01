"""The run engine end to end with the fake provider: failures, retries, duplicates, resume."""

from __future__ import annotations

from collections import Counter

import pytest

from pileorder.app import Pipeline
from pileorder.errors import ConfigChanged, ProviderError
from pileorder.manifest import MISSING_FROM_RESPONSE
from pileorder.providers import FakeProvider

from .conftest import BASE_CONFIG, make_image

CONFIG = BASE_CONFIG + """
batching:
  chunk_size: 4
  concurrency: 2
  max_attempts: 3
"""


def _images(job_dir, n: int) -> list[str]:
    ids = []
    for i in range(n):
        make_image(job_dir / "data" / f"img{i:02}.png", (i * 10 % 256, i, 50))
        ids.append(f"img{i:02}.png")
    return ids


@pytest.fixture
def make_pipeline(write_config, job_dir):
    opened: list[Pipeline] = []

    def _make(text: str = CONFIG) -> Pipeline:
        p = Pipeline.from_config(write_config(text))
        opened.append(p)
        return p

    yield _make
    for p in opened:
        p.close()


@pytest.fixture
def ids(job_dir) -> list[str]:
    return _images(job_dir, 10)


@pytest.fixture
def pipeline(make_pipeline, ids):
    p = make_pipeline()
    p.scan()
    return p


def _sent(provider: FakeProvider) -> Counter[str]:
    return Counter(i for call in provider.calls for i in call)


def test_happy_path_writes_every_result_once(pipeline, ids):
    fake = FakeProvider()
    result = pipeline.run(provider=fake)

    assert (result.done, result.failed, result.requests) == (10, 0, 3)
    assert set(_sent(fake).values()) == {1}
    item = pipeline.store.item(ids[0])
    assert item.status == "done" and item.attempts == 1 and item.run_mode == "full"
    assert item.result["category"] == "Shoes" and item.result["title"] == "title u1"
    assert item.config_hash == pipeline.spec.semantic_hash
    assert pipeline.status()["done"] == 10


def test_token_usage_is_split_over_units_and_adds_up(pipeline, ids):
    result = pipeline.run(provider=FakeProvider())
    items = [pipeline.store.item(i) for i in ids]
    assert sum(i.input_tokens for i in items) == result.usage.input_tokens == 100 * 10
    assert sum(i.output_tokens for i in items) == result.usage.output_tokens == 20 * 10


@pytest.mark.parametrize("behaviour", ["drop_last", "duplicate_first", "wrong_type"])
def test_only_the_broken_unit_is_retried(pipeline, behaviour):
    fake = FakeProvider([behaviour])
    result = pipeline.run(provider=fake)

    assert (result.done, result.failed) == (10, 0)
    sent = _sent(fake)
    assert [unit for unit, n in sent.items() if n > 1] == [list(fake.calls[0])[-1 if behaviour == "drop_last" else 0]]
    retried = pipeline.store.item(fake.calls[-1][0])
    assert retried.attempts == 2 and retried.error is None


def test_unknown_ids_in_the_answer_are_ignored(pipeline):
    fake = FakeProvider(["unknown_id"])
    result = pipeline.run(provider=fake)
    assert (result.done, result.requests) == (10, 3)


@pytest.mark.parametrize("behaviour", ["invalid_json", "empty", "refusal", "rate_limit"])
def test_a_failed_request_retries_its_units_and_the_run_goes_on(pipeline, behaviour):
    fake = FakeProvider([behaviour])
    result = pipeline.run(provider=fake)

    assert (result.done, result.failed) == (10, 0)
    first = fake.calls[0]
    assert all(_sent(fake)[u] == 2 for u in first)
    assert result.requests == 3 + 2  # 4 units retried in round 2 at half the chunk size


def test_a_poison_unit_fails_alone_and_its_neighbours_are_done(pipeline, ids):
    poison = ids[5]
    fake = FakeProvider(poison=[poison])
    result = pipeline.run(provider=fake)

    assert (result.done, result.failed) == (9, 1)
    item = pipeline.store.item(poison)
    assert item.status == "failed" and item.attempts == 3
    assert item.error == "model refused: I can't help with that. (after 3 attempts)"
    assert (poison,) in fake.calls  # the last round sent it alone
    sent = _sent(fake)
    assert all(sent[u] == 1 for u in ids[:4] + ids[8:])  # other requests were never touched
    assert sent[ids[4]] == 3 and sent[ids[6]] == 2  # 6 left the poison's request at half size


def test_failed_units_stay_failed_until_retry_failed(pipeline, ids):
    pipeline.run(provider=FakeProvider(poison=[ids[0]]))
    again = FakeProvider()
    assert pipeline.run(provider=again).requests == 0
    result = pipeline.run(provider=again, retry_failed=True)
    assert (result.done, result.failed) == (1, 0)
    assert pipeline.store.item(ids[0]).status == "done"


def test_non_transient_provider_error_stops_the_run_and_keeps_units_pending(pipeline):
    with pytest.raises(ProviderError, match="invalid API key"):
        pipeline.run(provider=FakeProvider(["auth_error"] * 10))
    assert pipeline.status()["pending"] == 10


def test_unit_unreadable_since_scan_fails_without_retry(pipeline, ids, job_dir):
    (job_dir / "data" / ids[1]).unlink()
    fake = FakeProvider()
    result = pipeline.run(provider=fake)

    assert (result.done, result.failed) == (9, 1)
    item = pipeline.store.item(ids[1])
    assert item.status == "failed" and item.error.startswith("cannot load")
    assert ids[1] not in _sent(fake)


def test_duplicates_are_sent_once_and_get_the_result(make_pipeline, ids, job_dir):
    make_image(job_dir / "data" / "zz-copy.png", (0, 0, 50))  # same pixels as img00.png
    p = make_pipeline()
    p.scan()
    fake = FakeProvider()
    p.run(provider=fake)

    assert "zz-copy.png" not in _sent(fake)
    copy, canon = p.store.item("zz-copy.png"), p.store.item("img00.png")
    assert copy.duplicate_of == "img00.png"
    assert (copy.status, copy.result, copy.input_tokens) == ("done", canon.result, 0)


def test_duplicate_found_after_the_run_gets_the_result_on_next_run(pipeline, job_dir):
    pipeline.run(provider=FakeProvider())
    make_image(job_dir / "data" / "zz-copy.png", (0, 0, 50))
    pipeline.scan()
    fake = FakeProvider()
    pipeline.run(provider=fake)
    assert fake.calls == []
    assert pipeline.store.item("zz-copy.png").status == "done"


def test_concurrency_is_bounded(make_pipeline, job_dir):
    _images(job_dir, 30)
    p = make_pipeline(CONFIG.replace("chunk_size: 4", "chunk_size: 1").replace("concurrency: 2", "concurrency: 3"))
    p.scan()
    fake = FakeProvider(latency_s=0.01)
    assert p.run(provider=fake).done == 30
    assert fake.max_in_flight == 3


def test_resume_after_a_crash_processes_nothing_twice(make_pipeline, ids):
    p = make_pipeline(CONFIG.replace("concurrency: 2", "concurrency: 1").replace("chunk_size: 4", "chunk_size: 2"))
    p.scan()
    crashing = FakeProvider(crash_on_call=3)
    with pytest.raises(RuntimeError, match="simulated crash"):
        p.run(provider=crashing)
    assert p.status()["done"] == 4  # two chunks committed before the crash
    lost = set(crashing.calls[2])

    resumed = FakeProvider()
    result = p.run(provider=resumed)
    assert result.done == 6
    assert set(_sent(resumed)) == set(ids) - set(i for c in crashing.calls[:2] for i in c)
    assert lost <= set(_sent(resumed))
    assert all(p.store.item(i).attempts == 1 for i in ids)

    nothing = FakeProvider()
    assert p.run(provider=nothing).requests == 0 and nothing.calls == []


def test_sample_resets_itself_and_run_reuses_its_results(pipeline):
    first = FakeProvider()
    assert pipeline.sample(3, seed=1, provider=first).done == 3
    again = FakeProvider()
    pipeline.sample(3, seed=1, provider=again)
    assert _sent(again) == _sent(first)  # same seed, same units, sample re-run freely

    full = FakeProvider()
    result = pipeline.run(provider=full)
    assert result.done == 7
    assert not set(_sent(full)) & set(_sent(first))  # sample results reused, not paid twice
    later = FakeProvider()
    pipeline.sample(3, seed=1, provider=later)
    assert pipeline.status()["done"] == 10  # sampling after a run never touches full results


def test_sample_results_from_another_config_are_redone_by_run(make_pipeline, ids):
    p = make_pipeline()
    p.scan()
    sampled = FakeProvider()
    p.sample(3, provider=sampled)
    p.close()

    changed = make_pipeline(CONFIG.replace("Label each photo.", "Label each product photo."))
    full = FakeProvider()
    assert changed.run(provider=full).done == 10
    assert set(_sent(sampled)) <= set(_sent(full))


def test_run_refuses_to_mix_configs_without_force(make_pipeline, ids):
    p = make_pipeline()
    p.scan()
    p.run(provider=FakeProvider())
    p.close()

    changed = make_pipeline(CONFIG.replace("Label each photo.", "Label each product photo."))
    with pytest.raises(ConfigChanged):
        changed.run(provider=FakeProvider())
    redo = FakeProvider()
    assert changed.run(provider=redo, force=True).done == 10
    assert changed.store.item(ids[0]).config_hash == changed.spec.semantic_hash
    assert changed.run(provider=FakeProvider()).requests == 0  # no longer stale


def test_chunking_settings_do_not_trip_the_config_guard(make_pipeline, ids):
    p = make_pipeline()
    p.scan()
    p.run(provider=FakeProvider())
    p.close()
    rechunked = make_pipeline(CONFIG.replace("chunk_size: 4", "chunk_size: 5"))
    assert rechunked.run(provider=FakeProvider()).requests == 0


def test_dry_run_estimates_without_touching_the_manifest(pipeline):
    before = pipeline.status()
    result = pipeline.run(dry_run=True)
    assert result.dry_run and result.requests == 3
    assert result.usage.input_tokens > 10  # images and prompt counted
    assert "rough" in result.estimate_note  # test-model has no documented image scheme
    assert result.usage.output_tokens > 0
    assert pipeline.status() == before
    assert "would be sent" in result.summary()


def test_unit_missing_every_time_fails_with_the_reason(make_pipeline, ids):
    p = make_pipeline(CONFIG.replace("concurrency: 2", "concurrency: 1"))
    p.scan()
    fake = FakeProvider(["drop_last", "ok", "ok", "drop_last", "drop_last"])
    result = p.run(provider=fake)

    assert (result.done, result.failed) == (9, 1)
    item = p.store.item(ids[3])
    assert (item.status, item.attempts) == ("failed", 3)
    assert item.error == f"{MISSING_FROM_RESPONSE} (after 3 attempts)"
