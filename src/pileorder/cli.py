"""Command line. Thin: parses arguments, calls the `Pipeline` facade, prints summaries."""

from __future__ import annotations

import json
import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer

from pileorder import __version__
from pileorder.app import Pipeline
from pileorder.engine import DEFAULT_SEED, Progress
from pileorder.errors import PileorderError
from pileorder.manifest import DeliveryRecord, RunRecord
from pileorder.models import Money, Usage
from pileorder.plugins import planned_features
from pileorder.scaffold import DEFAULT_TEMPLATE, TEMPLATES, init_job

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
def status(
    config: ConfigOption = Path("job.yaml"),
    as_json: Annotated[
        bool, typer.Option("--json", help="Print one JSON object instead of text, for scripts and schedulers.")
    ] = False,
) -> None:
    """Show unit counts by status, what has been spent, the last run and what is not delivered yet."""
    try:
        with Pipeline.from_config(config) as pipeline:
            counts = pipeline.status()
            usage, cost = pipeline.spent()
            last_run = pipeline.last_run()
            results, removed = pipeline.undelivered()
            last_delivery = pipeline.last_delivery()
    except PileorderError as e:
        raise _fail(e) from None
    if as_json:
        doc = _status_json(counts, usage, cost, last_run, results, removed, last_delivery)
        typer.echo(json.dumps(doc, indent=2))
        return
    duplicates = counts.pop("duplicates")
    typer.echo("  ".join(f"{k}: {v}" for k, v in counts.items() if v or k in ("pending", "done", "failed")))
    typer.echo(f"duplicates (processed once): {duplicates}")
    cost_text = f", cost {cost}" if cost else ""
    typer.echo(f"spent so far: {usage.input_tokens} in / {usage.output_tokens} out tokens{cost_text}")
    if last_run is not None:
        run, run_cost = last_run
        state = "" if run.finished_at else " (interrupted)"
        typer.echo(
            f"last run: #{run.id} {run.mode}, {run.started_at[:16].replace('T', ' ')} UTC{state}: done {run.done}, "
            f"failed {run.failed}, review {run.needs_review}, {run.input_tokens} in / {run.output_tokens} out tokens"
            + (f", cost {run_cost}" if run_cost else "")
        )
    since = f" since delivery {last_delivery.id}" if last_delivery else ""
    gone = f", {removed} gone from the pile" if removed else ""
    hint = " (pileorder export --new)" if results or removed else ""
    typer.echo(f"not delivered yet{since}: {results} results{gone}{hint}")


def _usd(money: Money | None) -> str | None:
    """Exact decimal string (never a float, never exponent notation); None when the price is unknown."""
    return None if money is None else format(money.amount, "f")


def _status_json(
    counts: dict[str, int],
    usage: Usage,
    cost: Money | None,
    last_run: tuple[RunRecord, Money | None] | None,
    results: int,
    removed: int,
    last_delivery: DeliveryRecord | None,
) -> dict[str, Any]:
    """`status --json`. The keys are a public contract (tests/test_status_json.py): add keys, never rename them."""
    run_doc = None
    if last_run is not None:
        run, run_cost = last_run
        run_doc = {
            "id": run.id,
            "mode": run.mode,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "done": run.done,
            "failed": run.failed,
            "needs_review": run.needs_review,
            "input_tokens": run.input_tokens,
            "output_tokens": run.output_tokens,
            "cost_usd": _usd(run_cost),
        }
    return {
        "pileorder_version": __version__,
        "counts": counts,
        "spent": {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cost_usd": _usd(cost),
            "prices_as_of": cost.prices_as_of if cost else None,
        },
        "last_run": run_doc,
        "undelivered": {
            "results": results,
            "removed": removed,
            "since_delivery": last_delivery.id if last_delivery else None,
        },
    }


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
        typer.Option(
            "--format", "-f", help="csv, json, jsonl, review, db (comma-separated or repeated); default: the config."
        ),
    ] = None,
    new: Annotated[
        bool,
        typer.Option("--new", help="Only what changed since the last --new, into output/deliveries/NNN-date/."),
    ] = False,
    delivery: Annotated[
        int | None,
        typer.Option("--delivery", min=1, help="Write the folder of an earlier delivery again (if it was lost)."),
    ] = None,
) -> None:
    """Write the results from the manifest to files. Calls no API; repeat it any time.

    With --new: only new and changed results since the last delivery, plus removed.csv for units that left the
    pile, each time into a folder of its own; the full export is not touched.
    """
    formats = [f.strip() for value in formats or [] for f in value.split(",") if f.strip()]
    if new and delivery is not None:
        raise typer.BadParameter("use --new or --delivery, not both")
    try:
        with Pipeline.from_config(config) as pipeline:
            if not new and delivery is None:
                for path in pipeline.export(formats or None):
                    typer.echo(f"Wrote {path}")
                return
            if delivery is not None:
                done = pipeline.redeliver(delivery, formats or None)
            else:
                done = pipeline.deliver(formats or None)
                if done is None:
                    last = pipeline.last_delivery()
                    since = f" since delivery {last.id}" if last else ""
                    typer.echo(f"Nothing new{since}: no delivery written.")
                    return
    except PileorderError as e:
        raise _fail(e) from None
    verb = "Rewrote" if done.rebuilt else "Wrote"
    typer.echo(f"{verb} delivery {done.id}: {done.units} results, {done.removed} removed -> {done.dir}")
    for path in done.outputs:
        typer.echo(f"  {path.name if isinstance(path, Path) else path}")
    if done.removed:
        typer.echo(f"{done.removed} units left the pile since the client got them: see removed.csv (nothing deleted).")


@app.command("eval")
def eval_(
    config: ConfigOption = Path("job.yaml"),
    gold: Annotated[
        Path | None, typer.Option("--gold", help="Gold CSV with the right answers; default: eval.gold in the config.")
    ] = None,
    id_column: Annotated[
        str | None, typer.Option("--id-column", help="Gold column with the unit id; default: eval.id_column or id.")
    ] = None,
    mode: Annotated[
        str | None,
        typer.Option("--mode", help="Score only results of `sample` or of `full` runs; default: whatever is there."),
    ] = None,
) -> None:
    """Compare the results with a gold file: accuracy per field, review sheet, cost per 1,000 units.

    Reads the manifest (no export needed) and calls no API. Writes eval.md and eval_mismatches.csv into
    the output folder.
    """
    if mode is not None and mode not in ("sample", "full"):
        raise typer.BadParameter("use sample or full", param_hint="--mode")
    try:
        with Pipeline.from_config(config) as pipeline:
            result = pipeline.eval(gold=gold, id_column=id_column, run_mode=mode)
    except PileorderError as e:
        raise _fail(e) from None
    typer.echo(result.summary())
    typer.echo(f"Report: {result.report_path}")
    typer.echo(f"Mismatches: {result.mismatches_path} ({result.mismatches})")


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
def init(
    directory: Annotated[Path, typer.Argument(help="Folder for the job; made if missing.")] = Path("."),
    template: Annotated[
        str, typer.Option("--template", "-t", help=f"What the job reads: {', '.join(TEMPLATES)}.")
    ] = DEFAULT_TEMPLATE,
    force: Annotated[bool, typer.Option("--force", help="Replace files that exist already.")] = False,
) -> None:
    """Create a job folder: job.yaml with a comment on every key, input/, output/, .env.example, .gitignore and
    NEXT_STEPS.md. Existing files are kept unless --force; .env is never touched.
    """
    try:
        result = init_job(directory, template, force=force)
    except PileorderError as e:
        raise _fail(e) from None
    where = result.directory
    typer.echo(f"Job folder {where} (template: {result.template})")
    for path in result.written:
        typer.echo(f"  created  {path.relative_to(where)}")
    for path in result.replaced:
        typer.echo(f"  replaced {path.relative_to(where)}")
    for path in result.kept:
        typer.echo(f"  kept     {path.relative_to(where)} (exists; --force replaces it)")
    go = "" if where.resolve() == Path.cwd().resolve() else f"cd {shlex.quote(str(where))} && "
    typer.echo(f"Next: read NEXT_STEPS.md, then {go}pileorder scan && pileorder sample --dry-run")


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
