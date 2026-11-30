"""Command line. Thin: parses arguments, calls the `Pipeline` facade, prints summaries."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from pileorder import __version__
from pileorder.app import Pipeline
from pileorder.errors import PileorderError
from pileorder.plugins import FEATURES, planned_features

app = typer.Typer(
    help="Turn piles of images into structured, checked data with AI.",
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
    except PileorderError as e:
        raise _fail(e) from None
    duplicates = counts.pop("duplicates")
    typer.echo("  ".join(f"{k}: {v}" for k, v in counts.items() if v or k in ("pending", "done", "failed")))
    typer.echo(f"duplicates (processed once): {duplicates}")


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
        typer.echo(f"- {p.feature} — {p.milestone}")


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
