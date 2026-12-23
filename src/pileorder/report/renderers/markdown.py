"""Sample report as markdown: totals, cost and projection first, then the results table, then the config."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

from pileorder.models import Money, ReportData

_CELL_MAX = 80


class MarkdownRenderer:
    format = "md"

    def render(self, data: ReportData, out_dir: Path) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "report.md"
        path.write_text(render_markdown(data), encoding="utf-8")
        return path


def render_markdown(data: ReportData) -> str:
    r = data.result
    processed = r.done + r.failed
    lines = [
        f"# Sample report: {data.job}",
        "",
        f"Model: {data.model}. Requests of up to {data.chunk_size} units, {data.concurrency} at a time.",
        "",
        "## Results",
        "",
        f"- Units processed: {processed}; {r.done} done ({r.needs_review} need review), {r.failed} failed",
        f"- Requests: {r.requests}; tokens: {r.usage.input_tokens:,} in / {r.usage.output_tokens:,} out",
        f"- Time: {_duration(r.elapsed_s)}",
    ]
    if data.files_per_unit is not None:
        avg, most = data.files_per_unit
        lines.append(
            f"- Photos per unit: {avg:.1f} on average, up to {most} (each photo adds input tokens; "
            "max_images_per_unit caps it)"
        )
    if data.prefix_share is not None:
        lines.append(
            f"- Shared instructions and schema: about {data.prefix_share:.0%} of input tokens "
            "(a larger chunk_size spreads them over more units)"
        )
    lines += ["", "## Cost", "", f"- Prices: {data.price_note}"]
    if data.cost is not None:
        lines += [
            f"- This sample: {format_money(data.cost)}",
            f"- Per unit (measured): {format_money(data.cost_per_unit)}",
        ]
    lines += ["", "## Projection for the full run", ""]
    if data.pending_units == 0:
        lines.append("- Nothing left to process: the sample covered every unit.")
    else:
        lines.append(f"- Units still to process: {data.pending_units:,}")
        if data.projected_cost is not None:
            lines.append(f"- Estimated cost: {format_money(data.projected_cost)}")
        if data.projected_time_s is not None:
            lines.append(
                f"- Estimated time: {_duration(data.projected_time_s)} at the throughput measured here "
                "(depends on the API key's rate limits)"
            )
    if data.cost_per_unit is not None:
        lines.append(f"- Per 1,000 units: {format_money(Money(data.cost_per_unit.amount * 1000))}")
    lines.append(
        "- Measured on a small random sample: treat it as an estimate, not a quote. Retries and longer answers "
        "on other units change it."
    )

    if data.review_by_field or data.failed_reasons:
        lines += ["", "## Problems", ""]
        for field, n in sorted(data.review_by_field.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"- `{field}`: {n} unit(s) need review")
        for reason, n in sorted(data.failed_reasons.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"- failed ({n}): {_esc(reason)}")

    lines += ["", "## Units", ""]
    if data.rows:
        header = ["id", "status", *data.fields, "review"]
        lines.append("| " + " | ".join(header) + " |")
        lines.append("|" + "---|" * len(header))
        for row in data.rows:
            lines.append("| " + " | ".join(_cells(row, data.fields)) + " |")
        if data.total_rows > len(data.rows):
            lines.append(f"\n{data.total_rows - len(data.rows)} more units are not shown; see the export.")
    else:
        lines.append("No units were processed.")

    if data.config_text:
        lines += ["", "## Config used", "", "```yaml", data.config_text.rstrip(), "```"]
    return "\n".join(lines) + "\n"


def _cells(row: Mapping[str, Any], fields: tuple[str, ...]) -> list[str]:
    status = row["status"] if row["status"] == "failed" else ("**review**" if row["needs_review"] else "done")
    review = "; ".join(row["review_reasons"]) or (row["error"] or "")
    return [_esc(row["id"]), status, *(_esc(_text(row[f])) for f in fields), _esc(review)]


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "; ".join(str(v) for v in value)
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _esc(text: str) -> str:
    text = " ".join(str(text).split()).replace("|", "\\|")
    return text if len(text) <= _CELL_MAX else text[: _CELL_MAX - 1] + "…"


def format_money(m: Money | None) -> str:
    if m is None:
        return "unknown"
    amount = m.amount
    digits = 2 if amount >= 1 else 4 if amount >= Decimal("0.01") else 6
    return f"${amount:,.{digits}f}"


def _duration(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.1f} s"
    if seconds < 90 * 60:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"
