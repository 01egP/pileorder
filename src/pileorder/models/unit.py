"""Units: one thing in the pile that gets one result row."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class UnitStatus(str, Enum):
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"
    SUBMITTED = "submitted"  # reserved for Batch mode (M4)


@dataclass(frozen=True)
class ScanEntry:
    """What an adapter finds on disk before hashing. `size` / `mtime_ns` let the scanner skip rehashing."""

    id: str
    source: Path
    kind: str
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class SkippedEntry:
    """Something the adapter saw but will not process, with the reason shown to the user."""

    id: str
    source: Path
    kind: str
    reason: str


@dataclass(frozen=True)
class Unit:
    id: str
    sources: tuple[Path, ...]
    kind: str
    content_hash: str
    duplicate_of: str | None = None


@dataclass(frozen=True)
class TextPart:
    text: str


@dataclass(frozen=True)
class ImagePart:
    data: bytes
    mime: str


Part = TextPart | ImagePart


@dataclass(frozen=True)
class UnitPayload:
    """What goes to the model for one unit — provider-agnostic."""

    unit_id: str
    parts: tuple[Part, ...]
