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
    latency_s: float = 0.0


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
    invalid: Mapping[str, str] = field(default_factory=dict)  # unit id -> reason
    usage: Usage = Usage()
    error: str | None = None

    def summary(self) -> str:
        return (
            f"chunk {self.chunk_id}: {len(self.done)} done, {len(self.missing_ids)} missing, "
            f"{len(self.invalid)} invalid" + (f", error: {self.error}" if self.error else "")
        )


@dataclass
class ChunkContext:
    """Mutable state shared by the actions that process one chunk."""

    spec: JobSpec
    units: tuple[Unit, ...]
    payloads: list[UnitPayload] = field(default_factory=list)
    request: ChunkRequest | None = None
    response: ProviderResponse | None = None
    matched: dict[str, Mapping[str, Any]] = field(default_factory=dict)  # unit id -> raw item
    results: list[UnitResult] = field(default_factory=list)
    missing_ids: list[str] = field(default_factory=list)
    invalid: dict[str, str] = field(default_factory=dict)
