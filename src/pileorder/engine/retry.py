"""RetryPolicy: after a chunk, which units go back to the queue and which give up.

Retries run in rounds: round 1 is the plan; each next round takes the units to retry and cuts them into
smaller requests (half the chunk size each round, down to 1). A unit that breaks every request it is in
(a "poison" unit) ends up alone and fails on its own instead of taking its neighbours with it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from pileorder.manifest import MISSING_FROM_RESPONSE
from pileorder.models import ChunkOutcome


@dataclass(frozen=True)
class RetryDecision:
    requeue: tuple[str, ...] = ()
    give_up: dict[str, str] = field(default_factory=dict)  # unit id -> reason


class RetryPolicy:
    def __init__(self, max_attempts: int) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self.max_attempts = max_attempts

    def decide(self, outcome: ChunkOutcome, attempts: Mapping[str, int]) -> RetryDecision:
        """`attempts` — how many times each unit has been sent in this run, including this chunk."""
        requeue: list[str] = []
        give_up = dict(outcome.failed)
        reasons = {**{i: MISSING_FROM_RESPONSE for i in outcome.missing_ids}, **outcome.invalid}
        for unit_id, reason in reasons.items():
            if attempts.get(unit_id, 0) >= self.max_attempts:
                give_up[unit_id] = f"{reason} (after {attempts[unit_id]} attempts)"
            else:
                requeue.append(unit_id)
        return RetryDecision(tuple(requeue), give_up)

    @staticmethod
    def chunk_size(base: int, round_no: int) -> int:
        """Round 1 uses the configured size; every retry round halves it, never below 1."""
        return max(1, base >> (round_no - 1))
