"""Registries for plugs, with planned plugs registered as stubs.

A planned plug is known by name and fails fast with the milestone it arrives in. The README
"Not included yet" list is generated from the same registries, so claims never run ahead of code.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

from pileorder.errors import ConfigError, NotYetAvailable

T = TypeVar("T")


@dataclass(frozen=True)
class Planned:
    socket: str
    kind: str
    feature: str
    milestone: str


_ALL_PLANNED: list[Planned] = []


class Registry(Generic[T]):
    def __init__(self, socket: str) -> None:
        self.socket = socket
        self._factories: dict[str, Callable[..., T]] = {}
        self._planned: dict[str, Planned] = {}

    def register(self, kind: str, factory: Callable[..., T]) -> None:
        self._planned.pop(kind, None)
        self._factories[kind] = factory

    def register_planned(self, kind: str, feature: str, milestone: str) -> None:
        if kind in self._factories:
            raise ValueError(f"{self.socket} '{kind}' is already implemented")
        planned = Planned(self.socket, kind, feature, milestone)
        self._planned[kind] = planned
        _ALL_PLANNED.append(planned)

    def ensure_available(self, kind: str) -> None:
        if kind in self._factories:
            return
        if kind in self._planned:
            p = self._planned[kind]
            raise NotYetAvailable(p.feature, p.milestone)
        raise ConfigError(f"unknown {self.socket} '{kind}'. Available: {', '.join(self.kinds()) or 'none'}")

    def reject_planned(self, kind: str) -> None:
        """Fail fast if `kind` is a planned stub; unknown kinds are left to `ensure_available` later."""
        if kind in self._planned and kind not in self._factories:
            p = self._planned[kind]
            raise NotYetAvailable(p.feature, p.milestone)

    def create(self, kind: str, *args: object, **kwargs: object) -> T:
        self.ensure_available(kind)
        return self._factories[kind](*args, **kwargs)

    def kinds(self) -> list[str]:
        return sorted(self._factories)

    def known(self) -> list[str]:
        return sorted({*self._factories, *self._planned})


# Planned features that are not plugs of a socket (config options, CLI commands).
FEATURES: Registry[object] = Registry("feature")
FEATURES.register_planned("group_by", "grouping several photos into one unit (folder / regex)", "M2")
FEATURES.register_planned("path_hint", "path as a hint to the model", "M2")
FEATURES.register_planned("path_fields", "fields taken from the file path", "M2")
FEATURES.register_planned("init", "`pileorder init` scaffold", "M3")
FEATURES.register_planned("halving", "isolating a failing unit by halving its chunk", "a later version")
FEATURES.register_planned("eval", "accuracy check against a gold file (`pileorder eval`)", "a later version")
FEATURES.register_planned("batch_mode", "Batch API mode (lower cost, results within 24 h)", "M4")


def planned_features() -> list[Planned]:
    """Every planned feature registered so far, for the "Not included yet" list."""
    return sorted(_ALL_PLANNED, key=lambda p: (p.milestone, p.socket, p.kind))
