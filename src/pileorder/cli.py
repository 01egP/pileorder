"""Command line. Thin: parses arguments, calls the `Pipeline` facade, prints summaries."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer

from pileorder import __version__
from pileorder.app import Pipeline
from pileorder.engine import DEFAULT_SEED, Progress
from pileorder.errors import PileorderError
from pileorder.plugins import FEATURES, planned_features

app = typer.Typer(
    help="Turn piles of images, PDFs or spreadsheet rows into structured, checked data with AI.",
    no_args_is_help=True,
    add_completion=False,
)

ConfigOption = Annotated[Path, typer.Option("--config", "-c", help="Job config (YAML).")]


def _fail(e: PileorderError) -> typer.Exit:
    typer.secho(f"Error: {e}", fg=typer.colors.RED, err=True)
    return typer.Exit(e.exit_code)


@app.command()
def scan(config: ConfigOption = Path("job.yaml")) -> None:
    """Find units on disk and record them in the manifest."""
    try:
        with Pipeline.from_config(config) as pipeline:
            report = pipeline.scan()
    except PileorderError as e:
        raise _fail(e) from None
    typer.echo(report.summary())


@app.command()
def status(config: ConfigOption = Path("job.yaml")) -> None:
    """Show unit counts by status."""
    try:
        with Pipeline.from_config(config) as pipeline:
            counts = pipeline.status()
            usage, cost = pipeline.spent()
    except PileorderError as e:
        raise _fail(e) from None
    duplicates = counts.pop("duplicates")
    typer.echo("  ".join(f"{k}: {v}" for k, v in counts.items() if v or k in ("pending", "done", "failed")))
    typer.echo(f"duplicates (processed once): {duplicates}")
    cost_text = f", cost {cost}" if cost else ""
    typer.echo(f"spent so far: {usage.input_tokens} in / {usage.output_tokens} out tokens{cost_text}")


DryRunOption = Annotated[
    bool, typer.Option("--dry-run", help="Build the requests and estimate tokens and cost; call no API.")
]


@app.command()
def sample(
    config: ConfigOption = Path("job.yaml"),
    n: Annotated[int, typer.Option("--n", "-n", min=1, help="How many random units to process.")] = 30,
    seed: Annotated[int, typer.Option(help="Random seed: the same seed picks the same units.")] = DEFAULT_SEED,
    dry_run: DryRunOption = False,
) -> None:
    """Process a random sample and write report.md with the measured cost and a projection for the full run.

    Each sample replaces the previous one, so edit the config and sample again as often as needed.
    """
    try:
        with Pipeline.from_config(config) as pipeline:
            line = _ProgressLine(pipeline)
            try:
                result = pipeline.sample(n, seed, dry_run=dry_run, on_progress=line.callback)
            finally:
                line.end()
            typer.echo(result.summary())
            if not dry_run and not result.interrupted:
                typer.echo(f"Report: {pipeline.report(result)}")
    except PileorderError as e:
        raise _fail(e) from None
    except KeyboardInterrupt:
        raise typer.Exit(130) from None


@app.command()
def run(
    config: ConfigOption = Path("job.yaml"),
    retry_failed: Annotated[bool, typer.Option("--retry-failed", help="Process failed units again.")] = False,
    limit: Annotated[int | None, typer.Option(min=1, help="Process at most this many units.")] = None,
    force: Annotated[
        bool, typer.Option("--force", help="After a config change, redo earlier results with the new config.")
    ] = False,
    dry_run: DryRunOption = False,
) -> None:
    """Process every pending unit. Safe to stop and re-run: finished units are never sent twice."""
    try:
        with Pipeline.from_config(config) as pipeline:
            line = _ProgressLine(pipeline)
            try:
                result = pipeline.run(
                    retry_failed=retry_failed, limit=limit, force=force, dry_run=dry_run, on_progress=line.callback
                )
            finally:
                line.end()
            if not dry_run and result.requests == 0 and not (result.done or result.failed):
                typer.echo("Nothing to process: every unit is done or failed (--retry-failed processes failed ones).")
                return
            typer.echo(result.summary())
            if not dry_run and result.done:
                typer.echo("Next: pileorder export")
    except PileorderError as e:
        raise _fail(e) from None
    except KeyboardInterrupt:
        raise typer.Exit(130) from None


@app.command()
def export(
    config: ConfigOption = Path("job.yaml"),
    formats: Annotated[
        list[str] | None,
        typer.Option("--format", "-f", help="csv, json, jsonl, review, db (comma-separated or repeated); default: the config."),
    ] = None,
) -> None:
    """Write the results from the manifest to files. Calls no API; repeat it any time."""
    formats = [f.strip() for value in formats or [] for f in value.split(",") if f.strip()]
    try:
        with Pipeline.from_config(config) as pipeline:
            paths = pipeline.export(formats or None)
    except PileorderError as e:
        raise _fail(e) from None
    for path in paths:
        typer.echo(f"Wrote {path}")


class _ProgressLine:
    """A one-line progress display on stderr, only when stderr is a terminal."""

    def __init__(self, pipeline: Pipeline) -> None:
        self.pipeline = pipeline
        self.enabled = sys.stderr.isatty()
        self.shown = False

    @property
    def callback(self) -> Callable[[Progress], None] | None:
        return self.show if self.enabled else None

    def show(self, p: Progress) -> None:
        self.shown = True
        cost = self.pipeline.costs.cost(p.usage)
        text = (
            f"done {p.done}/{p.total}  failed {p.failed}  review {p.needs_review}  retrying {p.retrying}  "
            f"requests {p.requests}" + (f"  {cost}" if cost else "")
        )
        sys.stderr.write("\r" + text.ljust(100))
        sys.stderr.flush()

    def end(self) -> None:
        if self.shown:
            sys.stderr.write("\n")
            self.shown = False


@app.command()
def init(directory: Annotated[Path, typer.Argument()] = Path(".")) -> None:
    """Create an example config and folder layout (planned)."""
    try:
        FEATURES.reject_planned("init")
    except PileorderError as e:
        raise _fail(e) from None


@app.command("not-included")
def not_included() -> None:
    """List planned features that are not in this version yet."""
    for p in planned_features():
        typer.echo(f"- {p.feature} ({p.milestone})")


def _version(value: bool) -> None:
    if value:
        typer.echo(f"pileorder {__version__}")
        raise typer.Exit()


@app.callback()
def _root(
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Show the version and exit.")
    ] = False,
) -> None:
    pass


def main() -> None:
    app()


if __name__ == "__main__":
    main()
