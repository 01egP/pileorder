from __future__ import annotations

import pytest

from pileorder.app import Pipeline
from pileorder.engine import RetryPolicy, RunPlanner
from pileorder.manifest import MISSING_FROM_RESPONSE, Candidate
from pileorder.models import BatchingSpec, ChunkOutcome, RunMode

from .conftest import BASE_CONFIG, make_image


def _planner(chunk_size: int = 3, cap: int = 12) -> RunPlanner:
    return RunPlanner(store=None, batching=BatchingSpec(chunk_size, 2, 3, cap))  # type: ignore[arg-type]


def test_cut_respects_chunk_size():
    units = [Candidate(f"u{i:02}", 1) for i in range(7)]
    chunks = _planner(3).cut(units)
    assert [len(c) for c in chunks] == [3, 3, 1]
    assert [i for c in chunks for i in c] == [u.id for u in units]


def test_cut_respects_image_cap_and_lets_a_big_unit_go_alone():
    units = [Candidate("a", 2), Candidate("b", 2), Candidate("c", 5), Candidate("d", 1)]
    assert _planner(10, cap=4).cut(units) == (("a", "b"), ("c",), ("d",))


def test_retry_rounds_halve_the_chunk_down_to_one():
    assert [RetryPolicy.chunk_size(6, r) for r in (1, 2, 3, 4)] == [6, 3, 1, 1]


def test_retry_policy_gives_up_after_max_attempts():
    outcome = ChunkOutcome("c", missing_ids=("a",), invalid={"b": "schema: bad"}, failed={"c": "cannot load"})
    policy = RetryPolicy(max_attempts=2)
    first = policy.decide(outcome, {"a": 1, "b": 1})
    assert set(first.requeue) == {"a", "b"} and first.give_up == {"c": "cannot load"}
    second = policy.decide(outcome, {"a": 2, "b": 2})
    assert second.requeue == ()
    assert second.give_up["a"] == f"{MISSING_FROM_RESPONSE} (after 2 attempts)"
    assert second.give_up["b"].startswith("schema: bad")


@pytest.fixture
def pipeline(write_config, job_dir):
    for i in range(20):
        make_image(job_dir / "data" / f"img{i:02}.png", (i * 12, 0, 0))
    make_image(job_dir / "data" / "copy.png", (0, 0, 0))  # same content as img00 → duplicate
    p = Pipeline.from_config(write_config(BASE_CONFIG))
    p.scan()
    yield p
    p.close()


def test_seeded_sample_is_reproducible_and_skips_duplicates(pipeline):
    planner = pipeline.planner()
    first = planner.sample(5, seed=7)
    again = planner.sample(5, seed=7)
    other = planner.sample(5, seed=8)
    ids = [i for c in first.chunks for i in c]
    assert first.mode is RunMode.SAMPLE and first.unit_count == 5
    assert first.chunks == again.chunks
    assert other.chunks != first.chunks
    assert "img00.png" not in ids  # duplicate of copy.png (the canonical unit is the smallest id)
    assert "img00.png" not in [i for c in planner.sample(21, seed=1).chunks for i in c]
    assert planner.sample(100).unit_count == 20


def test_full_plan_takes_pending_in_id_order_with_limit(pipeline):
    plan = pipeline.planner().full(pipeline.spec.semantic_hash, limit=8)
    ids = [i for c in plan.chunks for i in c]
    assert ids == sorted(ids) and len(ids) == 8
    assert all(len(c) <= pipeline.spec.batching.chunk_size for c in plan.chunks)
