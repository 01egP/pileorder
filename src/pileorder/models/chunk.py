"""Types that travel through one model request: request, response, per-unit results."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pileorder.models.job import JobSpec
from pileorder.models.unit import Unit, UnitPayload


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens)


@dataclass(frozen=True)
class CheckFailure:
    field: str
    value: Any
    reason: str
    suggestion: str | None = None


@dataclass(frozen=True)
class ChunkRequest:
    """One model request. Units are addressed by short ids (`u1..uN`) mapped back by `short_ids`."""

    chunk_id: str
    short_ids: Mapping[str, str]  # short id -> unit id
    payloads: tuple[UnitPayload, ...]
    system_prompt: str
    response_schema: Mapping[str, Any]


@dataclass(frozen=True)
class ProviderResponse:
    items: tuple[Mapping[str, Any], ...]
    usage: Usage
    finish_reason: str | None = None
    refusal: str | None = None
    error: str | None = None  # content could not be parsed (invalid JSON, empty content)
    latency_s: float = 0.0

    @property
    def problem(self) -> str | None:
        """Why the whole response is unusable, or None."""
        if self.refusal:
            return f"model refused: {self.refusal}"
        if self.error:
            return self.error
        return None


@dataclass(frozen=True)
class UnitResult:
    unit_id: str
    values: Mapping[str, Any]
    check_failures: tuple[CheckFailure, ...] = ()
    usage: Usage = Usage()

    @property
    def needs_review(self) -> bool:
        return bool(self.check_failures)


@dataclass(frozen=True)
class ChunkOutcome:
    chunk_id: str
    done: tuple[UnitResult, ...] = ()
    missing_ids: tuple[str, ...] = ()
    invalid: Mapping[str, str] = field(default_factory=dict)  # unit id -> reason; may be retried
    failed: Mapping[str, str] = field(default_factory=dict)  # unit id -> reason; never retried (e.g. unreadable)
    usage: Usage = Usage()
    error: str | None = None
    requested: bool = True  # False when no unit could be loaded and no request was sent

    @property
    def unit_ids(self) -> tuple[str, ...]:
        return (
            tuple(r.unit_id for r in self.done) + self.missing_ids + tuple(self.invalid) + tuple(self.failed)
        )

    def summary(self) -> str:
        return (
            f"chunk {self.chunk_id}: {len(self.done)} done, {len(self.missing_ids)} missing, "
            f"{len(self.invalid)} invalid, {len(self.failed)} failed"
            + (f", error: {self.error}" if self.error else "")
        )


@dataclass
class ChunkContext:
    """Mutable state shared by the actions that process one chunk."""

    spec: JobSpec
    units: tuple[Unit, ...]
    chunk_id: str = ""
    payloads: list[UnitPayload] = field(default_factory=list)
    request: ChunkRequest | None = None
    response: ProviderResponse | None = None
    matched: dict[str, Mapping[str, Any]] = field(default_factory=dict)  # unit id -> raw item
    results: list[UnitResult] = field(default_factory=list)
    missing_ids: list[str] = field(default_factory=list)
    invalid: dict[str, str] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    error: str | None = None  # the whole chunk failed (transient provider error, refusal, unparseable content)

    def outcome(self, chunk_id: str) -> ChunkOutcome:
        invalid = dict(self.invalid)
        if self.error is not None and self.request is not None:
            for unit_id in self.request.short_ids.values():
                if unit_id not in self.failed:
                    invalid[unit_id] = self.error
            missing: tuple[str, ...] = ()
            done: tuple[UnitResult, ...] = ()
        else:
            missing = tuple(self.missing_ids)
            done = tuple(self.results)
        usage = self.response.usage if self.response is not None else Usage()
        return ChunkOutcome(
            chunk_id=chunk_id,
            done=done,
            missing_ids=missing,
            invalid=invalid,
            failed=dict(self.failed),
            usage=usage,
            error=self.error,
            requested=self.request is not None,
        )
