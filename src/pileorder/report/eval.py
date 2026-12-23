"""Accuracy against a gold file (`pileorder eval`). Reads the gold CSV and the manifest; calls no API.

Each gold row names a unit by id and gives the right value of some fields. A unit is scored when it is `done`
(in the chosen kind of run); failed and unprocessed units are counted, not scored. Values are compared by the
field's type: text after trimming and casefolding, booleans and numbers by value, dates as dates, lists as sets.
An empty gold cell means the right answer is an empty field. A field with a level separator (`eval.hierarchy`)
is also scored level by level, and an answer that stops at a node above the right one is told apart from a
wrong branch.

The gold file is read into memory (it is a hand-checked set, hundreds or thousands of rows); the manifest is
read one unit at a time by id.
"""

from __future__ import annotations

import csv
import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pileorder.errors import ConfigError
from pileorder.export.files import atomic_write, cell
from pileorder.job.docs import doc_url
from pileorder.manifest import ItemRow, ManifestStore
from pileorder.models import EvalSpec, FieldSpec, FieldType, JobSpec, Money, Usage
from pileorder.report.cost import CostEstimator
from pileorder.report.renderers.markdown import format_money

TRUE_WORDS = frozenset({"true", "1", "yes", "y"})
FALSE_WORDS = frozenset({"false", "0", "no", "n"})
LIST_SEPARATOR = ";"  # gold lists are written as in results.csv: `a; b; c`

REPORT_NAME = "eval.md"
MISMATCHES_NAME = "eval_mismatches.csv"
MISMATCH_COLUMNS = ("id", "field", "got", "want", "kind", "needs_review")
_REPORT_ROWS = 50  # mismatches listed in eval.md; every one is in eval_mismatches.csv

# Mismatch kinds
WRONG = "wrong"
EMPTY = "empty"  # no answer where the gold has one
NOT_EMPTY = "should be empty"
HIGHER = "higher node"  # the answer is an ancestor of the right node: right path, stopped early
DEEPER = "deeper node"  # the answer is below the right node: right path, went too far
FAILED = "failed"
NO_RESULT = "no result"


@dataclass(frozen=True)
class Mismatch:
    id: str
    field: str  # empty for a unit without a result
    got: str
    want: str
    kind: str
    needs_review: bool


@dataclass
class FieldScore:
    name: str
    column: str
    separator: str | None = None
    correct: int = 0
    scored: int = 0
    # Hierarchical fields: per level k (1-based), units whose gold reaches level k / of them right up to level k.
    level_total: list[int] = field(default_factory=list)
    level_correct: list[int] = field(default_factory=list)
    higher: int = 0
    deeper: int = 0

    @property
    def accuracy(self) -> float | None:
        return self.correct / self.scored if self.scored else None

    def count_level(self, got: Sequence[str], want: Sequence[str]) -> None:
        while len(self.level_total) < len(want):
            self.level_total.append(0)
            self.level_correct.append(0)
        for k in range(1, len(want) + 1):
            self.level_total[k - 1] += 1
            if list(got[:k]) == list(want[:k]) and len(got) >= k:
                self.level_correct[k - 1] += 1


@dataclass(frozen=True)
class ReviewScore:
    """Does the review sheet catch the errors? Counted over scored units; "right" = every field right."""

    flagged: int = 0
    flagged_right: int = 0
    unflagged: int = 0
    unflagged_right: int = 0

    @property
    def wrong(self) -> int:
        return self.flagged - self.flagged_right + self.unflagged - self.unflagged_right

    @property
    def caught(self) -> int:
        """Units with a wrong field that were flagged for review."""
        return self.flagged - self.flagged_right


@dataclass(frozen=True)
class EvalResult:
    job: str
    gold: Path
    run_mode: str | None
    gold_rows: int
    scored: int
    failed: int
    no_result: Mapping[str, int]  # reason -> units
    fields: tuple[FieldScore, ...]
    review: ReviewScore
    usage: Usage
    cost: Money | None
    price_note: str
    mismatches: int
    report_path: Path | None = None
    mismatches_path: Path | None = None

    @property
    def all_right(self) -> int:
        return self.review.flagged_right + self.review.unflagged_right

    def cost_per_1000(self) -> Money | None:
        if self.cost is None or not self.scored:
            return None
        return CostEstimator.scale(self.cost, Decimal(1000) / self.scored)

    def summary(self) -> str:
        not_scored = sum(self.no_result.values())
        lines = [
            f"Gold rows: {self.gold_rows}; scored {self.scored} (done), failed {self.failed}, without a result "
            f"{not_scored}" + _mode_note(self.run_mode)
        ]
        for f in self.fields:
            lines.append(f"  {f.name}: {f.correct}/{f.scored} right{_pct(f.accuracy)}{_levels_inline(f)}")
        if self.scored:
            lines.append(f"Every field right: {self.all_right}/{self.scored}{_pct(self.all_right / self.scored)}")
            r = self.review
            lines.append(
                f"Review sheet: {r.flagged} flagged; {r.caught} of the {r.wrong} units with a wrong field are flagged"
            )
            per_unit_in = self.usage.input_tokens / self.scored
            per_unit_out = self.usage.output_tokens / self.scored
            cost = self.cost_per_1000()
            lines.append(
                f"Tokens per unit: {per_unit_in:,.0f} in / {per_unit_out:,.0f} out"
                + (f"; about {format_money(cost)} per 1,000 units" if cost is not None else "")
            )
        return "\n".join(lines)


class Evaluator:
    def __init__(self, spec: JobSpec, eval_spec: EvalSpec, store: ManifestStore, costs: CostEstimator) -> None:
        self.spec = spec
        self.ev = eval_spec
        self.store = store
        self.costs = costs

    def evaluate(self, run_mode: str | None = None, out_dir: Path | None = None) -> EvalResult:
        """Score the results against the gold file and write `eval.md` and `eval_mismatches.csv` into `out_dir`
        (default: `output.dir`). Nothing is written when the gold file or a value in it cannot be read."""
        header, rows = self._read_gold()
        scores = self._field_scores(header)
        compared = {s.name: self.spec.field(s.name) for s in scores}

        mismatches: list[Mismatch] = []
        no_result: dict[str, int] = {}
        scored = failed = 0
        review = _ReviewCounter()
        usage = Usage()
        for unit_id, gold in rows:
            item = self._item(unit_id)
            reason = _no_result_reason(item, run_mode)
            if reason is not None:
                no_result[reason] = no_result.get(reason, 0) + 1
                mismatches.append(Mismatch(unit_id, "", "", "", f"{NO_RESULT}: {reason}", False))
                continue
            assert item is not None
            if item.status == "failed":
                failed += 1
                mismatches.append(Mismatch(unit_id, "", "", "", f"{FAILED}: {item.error or ''}".strip(), False))
                continue
            scored += 1
            usage = usage + Usage(item.input_tokens, item.output_tokens)
            values = item.result or {}
            unit_right = True
            for score in scores:
                kind = self._score_value(score, compared[score.name], values.get(score.name), gold, unit_id)
                if kind is not None:
                    unit_right = False
                    mismatches.append(
                        Mismatch(
                            unit_id,
                            score.name,
                            cell(values.get(score.name)),
                            gold[score.column].strip(),
                            kind,
                            item.needs_review,
                        )
                    )
            review.add(item.needs_review, unit_right)

        cost = self.costs.cost(usage) if scored else None
        result = EvalResult(
            job=self.spec.job,
            gold=self.ev.gold,
            run_mode=run_mode,
            gold_rows=len(rows),
            scored=scored,
            failed=failed,
            no_result=no_result,
            fields=tuple(scores),
            review=review.freeze(),
            usage=usage,
            cost=cost,
            price_note=self.costs.note(self.spec.model.name),
            mismatches=len(mismatches),
        )
        out = out_dir or self.spec.output.dir
        mismatches_path = _write_mismatches(out / MISMATCHES_NAME, mismatches)
        report_path = out / REPORT_NAME
        with atomic_write(report_path) as fh:
            fh.write(render_eval(result, mismatches))
        return replace(result, report_path=report_path, mismatches_path=mismatches_path)

    # --- gold file ---

    def _read_gold(self) -> tuple[list[str], list[tuple[str, dict[str, str]]]]:
        path = self.ev.gold
        encoding = "utf-8-sig" if self.ev.encoding.replace("_", "-").lower() in ("utf-8", "utf8") else self.ev.encoding
        try:
            with path.open(encoding=encoding, newline="") as fh:
                reader = csv.DictReader(fh, delimiter=self.ev.delimiter)
                header = [h.strip() for h in reader.fieldnames or []]
                reader.fieldnames = header
                if self.ev.id_column not in header:
                    raise _error(f"gold file {path} has no id column '{self.ev.id_column}' (columns: {_cols(header)})")
                rows: list[tuple[str, dict[str, str]]] = []
                seen: set[str] = set()
                for row in reader:
                    line = reader.line_num
                    unit_id = (row.get(self.ev.id_column) or "").strip()
                    if not unit_id:
                        if any((v or "").strip() for v in row.values() if isinstance(v, str)):
                            raise _error(f"gold file {path}, line {line}: empty id")
                        continue
                    if unit_id in seen:
                        raise _error(f"gold file {path}, line {line}: id '{unit_id}' is listed twice")
                    seen.add(unit_id)
                    rows.append((unit_id, {k: v or "" for k, v in row.items() if isinstance(k, str)}))
        except OSError as e:
            raise _error(f"cannot read gold file {path}: {e.strerror}") from e
        except UnicodeDecodeError as e:
            raise _error(f"gold file {path} is not {self.ev.encoding}: {e.reason} (set eval.encoding)") from e
        except csv.Error as e:
            raise _error(f"gold file {path}: {e}") from e
        if not rows:
            raise _error(f"gold file {path} has no rows")
        return header, rows

    def _field_scores(self, header: list[str]) -> list[FieldScore]:
        if self.ev.fields:
            missing = sorted(c for c in self.ev.fields.values() if c not in header)
            if missing:
                raise _error(
                    f"gold file {self.ev.gold} has no column(s) {', '.join(missing)} (columns: {_cols(header)})"
                )
            pairs = list(self.ev.fields.items())
        else:
            pairs = [(f.name, f.name) for f in self.spec.fields if f.name in header and f.name != self.ev.id_column]
            if not pairs:
                raise _error(
                    f"no column of the gold file {self.ev.gold} is named after a field (columns: {_cols(header)}); "
                    "map them in eval.fields"
                )
        names = {name for name, _ in pairs}
        unused = sorted((set(self.ev.hierarchy) | set(self.ev.rename)) - names)
        if unused:
            raise _error(f"eval.hierarchy / eval.rename name field(s) that are not compared: {', '.join(unused)}")
        return [FieldScore(name, column, self.ev.hierarchy.get(name)) for name, column in pairs]

    def _item(self, unit_id: str) -> ItemRow | None:
        try:
            return self.store.item(unit_id)
        except KeyError:
            return None

    # --- comparison ---

    def _score_value(
        self, score: FieldScore, spec: FieldSpec, got: Any, gold: Mapping[str, str], unit_id: str
    ) -> str | None:
        """None when right, else the mismatch kind. Counts into `score`."""
        want = self._gold_value(score.name, gold[score.column])
        score.scored += 1
        if want == "":
            right = _is_empty(got)
            score.correct += right
            return None if right else NOT_EMPTY
        if _is_empty(got):
            if score.separator is not None:
                score.count_level([], _levels(want, score.separator))
            return EMPTY
        if score.separator is not None:
            kind = _compare_levels(score, str(got), want)
        else:
            kind = None if _equal(spec, got, want, unit_id, score.column) else WRONG
        score.correct += kind is None
        return kind

    def _gold_value(self, name: str, raw: str) -> str:
        value = raw.strip()
        renames = self.ev.rename.get(name)
        if renames:
            if value in renames:
                return renames[value].strip()
            folded = {k.casefold(): v for k, v in renames.items()}
            return folded.get(value.casefold(), value).strip()
        return value


class _ReviewCounter:
    def __init__(self) -> None:
        self.counts = [0, 0, 0, 0]  # flagged, flagged right, unflagged, unflagged right

    def add(self, flagged: bool, right: bool) -> None:
        base = 0 if flagged else 2
        self.counts[base] += 1
        self.counts[base + 1] += right

    def freeze(self) -> ReviewScore:
        return ReviewScore(*self.counts)


def _no_result_reason(item: ItemRow | None, run_mode: str | None) -> str | None:
    if item is None:
        return "not in the manifest (scan first, or check the id column)"
    if item.status not in ("done", "failed"):
        return item.status
    if run_mode is not None and item.run_mode != run_mode:
        return f"processed by {item.run_mode}, not {run_mode}"
    return None


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return not any(str(v).strip() for v in value)
    return False


def _text(value: str) -> str:
    return " ".join(value.split()).casefold()


def _levels(value: str, separator: str) -> list[str]:
    return [_text(part) for part in value.split(separator.strip() or separator)]


def _compare_levels(score: FieldScore, got: str, want: str) -> str | None:
    assert score.separator is not None
    g, w = _levels(got, score.separator), _levels(want, score.separator)
    score.count_level(g, w)
    if g == w:
        return None
    if len(g) < len(w) and w[: len(g)] == g:
        score.higher += 1
        return HIGHER
    if len(g) > len(w) and g[: len(w)] == w:
        score.deeper += 1
        return DEEPER
    return WRONG


def _equal(spec: FieldSpec, got: Any, want: str, unit_id: str, column: str) -> bool:
    t = spec.type
    if t in (FieldType.STRING, FieldType.ENUM):
        return _text(str(got)) == _text(want)
    if t is FieldType.BOOLEAN:
        word = want.casefold()
        if word not in TRUE_WORDS | FALSE_WORDS:
            raise _gold_error(unit_id, column, want, "a boolean (true / false, yes / no, 1 / 0)")
        return isinstance(got, bool) and got == (word in TRUE_WORDS)
    if t in (FieldType.INTEGER, FieldType.NUMBER):
        try:
            expected = Decimal(want)
        except InvalidOperation:
            raise _gold_error(unit_id, column, want, "a number") from None
        try:
            return not isinstance(got, bool) and Decimal(str(got)) == expected
        except InvalidOperation:
            return False
    if t is FieldType.DATE:
        try:
            expected_date = dt.date.fromisoformat(want)
        except ValueError:
            raise _gold_error(unit_id, column, want, "a date as YYYY-MM-DD") from None
        try:
            return dt.date.fromisoformat(str(got).strip()) == expected_date
        except ValueError:
            return False
    if t is FieldType.LIST_STRING:
        items = got if isinstance(got, list) else [got]
        return {_text(str(v)) for v in items if str(v).strip()} == {
            _text(v) for v in want.split(LIST_SEPARATOR) if v.strip()
        }
    raise AssertionError(f"unhandled field type {t}")


# --- output ---


def _write_mismatches(path: Path, mismatches: list[Mismatch]) -> Path:
    with atomic_write(path, newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(MISMATCH_COLUMNS)
        for m in mismatches:
            writer.writerow([m.id, m.field, m.got, m.want, m.kind, cell(m.needs_review)])
    return path


def render_eval(r: EvalResult, mismatches: Sequence[Mismatch] = ()) -> str:
    lines = [
        f"# Accuracy check: {r.job}",
        "",
        f"Gold file: `{r.gold.name}`, {r.gold_rows} rows{_mode_note(r.run_mode)}.",
        "",
        "## Coverage",
        "",
        f"- Scored (done): {r.scored}",
        f"- Failed: {r.failed}",
    ]
    lines += [f"- Without a result, {reason}: {n}" for reason, n in sorted(r.no_result.items())]
    lines += ["", "## Fields", "", "| Field | Right | Scored | Accuracy |", "|---|---|---|---|"]
    for f in r.fields:
        lines.append(f"| {f.name} | {f.correct} | {f.scored} | {_pct(f.accuracy, bare=True)} |")
    if r.scored:
        lines.append(f"| **every field** | {r.all_right} | {r.scored} | {_pct(r.all_right / r.scored, bare=True)} |")
    for f in r.fields:
        if f.separator is not None and f.level_total:
            lines += ["", f"### {f.name} by level", "", "| Level | Right up to this level | Units |", "|---|---|---|"]
            for k, (right, total) in enumerate(zip(f.level_correct, f.level_total, strict=True), start=1):
                lines.append(f"| {k} | {_pct(right / total if total else None, bare=True)} | {total} |")
            lines += [
                "",
                (
                    f"Stopped at a node above the right one (right path): {f.higher}. "
                    f"Went below the right node: {f.deeper}."
                ),
            ]
    rv = r.review
    lines += ["", "## Review sheet", ""]
    if r.scored:
        lines += [
            (
                f"- Flagged for review: {rv.flagged} of {r.scored}; every field right among them: "
                f"{rv.flagged_right}{_pct(rv.flagged_right / rv.flagged if rv.flagged else None)}"
            ),
            (
                f"- Not flagged: {rv.unflagged}; every field right among them: "
                f"{rv.unflagged_right}{_pct(rv.unflagged_right / rv.unflagged if rv.unflagged else None)}"
            ),
            f"- Units with a wrong field: {rv.wrong}; flagged: {rv.caught}"
            + _pct(rv.caught / rv.wrong if rv.wrong else None),
        ]
    else:
        lines.append("- Nothing scored.")
    lines += ["", "## Cost", "", f"- Prices: {r.price_note}"]
    if r.scored:
        lines.append(
            f"- Tokens of the scored units: {r.usage.input_tokens:,} in / {r.usage.output_tokens:,} out "
            f"(each unit's share of its request; a duplicate shares its original's answer and adds none)"
        )
        if r.cost is not None:
            lines += [f"- Their cost: {format_money(r.cost)}", f"- Per 1,000 units: {format_money(r.cost_per_1000())}"]
    lines += ["", "## Mismatches", ""]
    if not mismatches:
        lines.append("None.")
    else:
        shown = list(mismatches)[:_REPORT_ROWS]
        lines += ["| id | field | got | want | kind | review |", "|---|---|---|---|---|---|"]
        lines += [
            f"| {_md(m.id)} | {m.field} | {_md(m.got)} | {_md(m.want)} | {m.kind} | {cell(m.needs_review)} |"
            for m in shown
        ]
        if len(mismatches) > len(shown):
            lines += ["", f"First {len(shown)} of {len(mismatches)}; all of them are in `{MISMATCHES_NAME}`."]
    return "\n".join(lines) + "\n"


def _pct(share: float | None, *, bare: bool = False) -> str:
    if share is None:
        return "-" if bare else ""
    text = f"{share:.0%}"
    return text if bare else f" ({text})"


def _levels_inline(f: FieldScore) -> str:
    if f.separator is None or not f.level_total:
        return ""
    parts = [
        f"L{k} {right / total:.0%}"
        for k, (right, total) in enumerate(zip(f.level_correct, f.level_total, strict=True), 1)
    ]
    return f"; by level {', '.join(parts)}; higher node {f.higher}, deeper {f.deeper}"


def _mode_note(run_mode: str | None) -> str:
    return f" (results of {run_mode} runs only)" if run_mode else ""


def _md(text: str) -> str:
    text = text.replace("|", "\\|").replace("\n", " ")
    return text if len(text) <= 80 else text[:79] + "…"


def _cols(header: Sequence[str]) -> str:
    return ", ".join(header) or "none"


def _error(message: str) -> ConfigError:
    return ConfigError(f"eval: {message}\n  See {doc_url('eval')}")


def _gold_error(unit_id: str, column: str, value: str, expected: str) -> ConfigError:
    return _error(f"gold value '{value}' in column {column} (id {unit_id}) is not {expected}")
