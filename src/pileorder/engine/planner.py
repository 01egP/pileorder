"""RunPlanner: which units go into this run and how they are cut into requests. Returns plain data."""

from __future__ import annotations

import random
from collections.abc import Sequence

from pileorder.manifest import Candidate, ManifestStore
from pileorder.models import BatchingSpec, RunMode, RunPlan

DEFAULT_SEED = 42


class RunPlanner:
    def __init__(self, store: ManifestStore, batching: BatchingSpec) -> None:
        self.store = store
        self.batching = batching

    def sample(self, n: int, seed: int = DEFAULT_SEED) -> RunPlan:
        """A seeded random subset of pending units. Same pending set + same seed → same units.

        Call `store.reset_sample()` first so the previous sample's units are candidates again.
        """
        if n < 1:
            raise ValueError("sample size must be at least 1")
        candidates = self.store.sample_candidates()
        picked = random.Random(seed).sample(candidates, min(n, len(candidates)))
        picked.sort(key=lambda c: c.id)
        return RunPlan(RunMode.SAMPLE, self.cut(picked), seed=seed, limit=n)

    def full(
        self, config_hash: str, *, retry_failed: bool = False, force: bool = False, limit: int | None = None
    ) -> RunPlan:
        candidates = self.store.full_candidates(config_hash, retry_failed=retry_failed, force=force)
        if limit is not None:
            candidates = candidates[:limit]
        return RunPlan(RunMode.FULL, self.cut(candidates), limit=limit)

    def cut(self, units: Sequence[Candidate], chunk_size: int | None = None) -> tuple[tuple[str, ...], ...]:
        """Greedy O(N) cut: at most `chunk_size` units and `max_images_per_request` images per request.

        A unit with more images than the cap still goes alone in its own request.
        """
        size = chunk_size or self.batching.chunk_size
        cap = self.batching.max_images_per_request
        chunks: list[tuple[str, ...]] = []
        current: list[str] = []
        images = 0
        for unit in units:
            if current and (len(current) >= size or images + unit.images > cap):
                chunks.append(tuple(current))
                current, images = [], 0
            current.append(unit.id)
            images += unit.images
        if current:
            chunks.append(tuple(current))
        return tuple(chunks)
