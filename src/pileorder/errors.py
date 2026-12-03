"""Error types. Everything a user can cause is a `PileorderError`; the CLI prints it without a traceback."""

from __future__ import annotations


class PileorderError(Exception):
    """Base class for errors that are reported to the user as a clean message."""

    exit_code = 1


class ConfigError(PileorderError):
    """The job config is invalid or refers to something that cannot be loaded."""

    exit_code = 2


class NotYetAvailable(PileorderError):
    """A planned feature was requested before the milestone that delivers it."""

    exit_code = 3

    def __init__(self, feature: str, milestone: str) -> None:
        self.feature = feature
        self.milestone = milestone
        super().__init__(f"{feature} is planned for {milestone}; not available in this version.")


class ProviderError(PileorderError):
    """A model provider failed. `transient` errors may be retried."""

    def __init__(self, message: str, *, transient: bool) -> None:
        self.transient = transient
        super().__init__(message)


class ConfigChanged(PileorderError):
    """`run` found full results produced by a different config; mixing them needs `--force`."""

    exit_code = 4

    def __init__(self, stale: int) -> None:
        self.stale = stale
        super().__init__(
            f"the config changed since {stale} units were processed by `run`. Re-run with --force to process "
            "them again with the new config, or restore the old config to continue."
        )


class ExportError(PileorderError):
    """Writing results to their target failed (a database refused the rows or could not be reached)."""


class ManifestError(PileorderError):
    """The manifest database is missing, corrupt or from an incompatible version."""


class UnreadableInput(Exception):
    """An input file cannot be read or decoded. Raised by adapters; the scanner turns it into `skipped`."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)
