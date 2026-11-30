"""Orchestrator: executes a `RunPlan` with a bounded queue and a fixed set of consumers.

At most `concurrency` chunks have payloads in memory; model calls share one semaphore. After each chunk
the manifest is updated in one transaction, so a crash or Ctrl+C loses only the chunks in flight — their
units stay `pending` and the next `run` picks them up. Progress comes from in-memory counters, never from
per-chunk `COUNT` queries.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from pileorder.engine.planner import RunPlanner
from pileorder.engine.retry import RetryPolicy
from pileorder.engine.worker import ChunkWorker
from pileorder.manifest import Candidate, ManifestStore
from pileorder.models import ChunkOutcome, RunMode, RunPlan, RunResult, Usage


@dataclass
class Progress:
    total: int
    done: int = 0
    failed: int = 0
    needs_review: int = 0
    requests: int = 0
    retrying: int = 0
    usage: Usage = field(default_factory=Usage)

    @property
    def remaining(self) -> int:
        return self.total - self.done - self.failed


class Orchestrator:
    def __init__(
        self,
        store: ManifestStore,
        worker: ChunkWorker,
        planner: RunPlanner,
        retry: RetryPolicy,
        concurrency: int,
        *,
        commit: bool = True,
        on_progress: Callable[[Progress], None] | None = None,
    ) -> None:
        """`commit=False` is the dry run: requests are built and measured, the manifest is not touched."""
        self.store = store
        self.worker = worker
        self.planner = planner
        self.retry = retry
        self.concurrency = concurrency
        self.commit = commit
        self.on_progress = on_progress
        self.last_result: RunResult | None = None

    async def execute(self, plan: RunPlan, config_hash: str) -> RunResult:
        progress = Progress(total=plan.unit_count)
        attempts: dict[str, int] = {}
        images: dict[str, int] = {}
        run_id = self.store.begin_run(plan.mode, config_hash) if self.commit else 0
        started = time.monotonic()
        interrupted = False
        try:
            chunks: Sequence[tuple[str, ...]] = plan.chunks
            round_no = 1
            while chunks:
                retry_ids = await self._round(
                    chunks, round_no, plan.mode, run_id, config_hash, progress, attempts, images
                )
                if not retry_ids or not self.commit:
                    break
                round_no += 1
                size = self.retry.chunk_size(self.planner.batching.chunk_size, round_no)
                chunks = self.planner.cut([Candidate(i, images.get(i, 1)) for i in sorted(retry_ids)], size)
                progress.retrying = 0
        except (asyncio.CancelledError, KeyboardInterrupt):
            interrupted = True
            raise
        finally:
            result = RunResult(
                mode=plan.mode,
                done=progress.done,
                failed=progress.failed,
                needs_review=progress.needs_review,
                usage=progress.usage,
                elapsed_s=time.monotonic() - started,
                requests=progress.requests,
                interrupted=interrupted,
                dry_run=not self.commit,
            )
            self.last_result = result
            if self.commit:
                self.store.finish_run(
                    run_id,
                    done=result.done,
                    failed=result.failed,
                    needs_review=result.needs_review,
                    input_tokens=result.usage.input_tokens,
                    output_tokens=result.usage.output_tokens,
                )
        return result

    async def _round(
        self,
        chunks: Sequence[tuple[str, ...]],
        round_no: int,
        mode: RunMode,
        run_id: int,
        config_hash: str,
        progress: Progress,
        attempts: dict[str, int],
        images: dict[str, int],
    ) -> list[str]:
        queue: asyncio.Queue[tuple[str, tuple[str, ...]] | None] = asyncio.Queue(maxsize=self.concurrency)
        retry_ids: list[str] = []

        async def produce() -> None:
            for n, ids in enumerate(chunks, start=1):
                await queue.put((f"r{round_no}-c{n}", ids))
            for _ in range(self.concurrency):
                await queue.put(None)

        async def consume() -> None:
            while (job := await queue.get()) is not None:
                chunk_id, ids = job
                units = self.store.units(ids)
                for u in units:
                    images[u.id] = len(u.sources)
                outcome = await self.worker.process(chunk_id, units)
                self._settle(outcome, mode, run_id, config_hash, progress, attempts, retry_ids)

        tasks = [asyncio.create_task(produce())] + [asyncio.create_task(consume()) for _ in range(self.concurrency)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
            for task in done:
                if not task.cancelled() and task.exception() is not None:
                    raise task.exception()  # type: ignore[misc]
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return retry_ids

    def _settle(
        self,
        outcome: ChunkOutcome,
        mode: RunMode,
        run_id: int,
        config_hash: str,
        progress: Progress,
        attempts: dict[str, int],
        retry_ids: list[str],
    ) -> None:
        if outcome.requested:
            progress.requests += 1
        progress.usage = progress.usage + outcome.usage
        if not self.commit:
            self._report(progress)
            return
        for unit_id in outcome.unit_ids:
            if unit_id not in outcome.failed:
                attempts[unit_id] = attempts.get(unit_id, 0) + 1
        decision = self.retry.decide(outcome, attempts)
        self.store.commit_chunk(outcome, run_id=run_id, mode=mode, config_hash=config_hash, give_up=decision.give_up)
        progress.done += len(outcome.done)
        progress.needs_review += sum(r.needs_review for r in outcome.done)
        progress.failed += len(decision.give_up)
        progress.retrying += len(decision.requeue)
        retry_ids.extend(decision.requeue)
        self._report(progress)

    def _report(self, progress: Progress) -> None:
        if self.on_progress is not None:
            self.on_progress(progress)
