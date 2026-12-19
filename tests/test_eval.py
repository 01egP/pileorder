"""`pileorder eval`: scoring against a gold file, with answers scripted per unit (no API key)."""

from __future__ import annotations

import csv
import textwrap
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from pileorder.app import Pipeline
from pileorder.cli import app
from pileorder.errors import ConfigError
from pileorder.job.loader import load_raw
from pileorder.models import ChunkRequest, ProviderResponse
from pileorder.providers import FakeProvider
from pileorder.providers.fake import fake_values

runner = CliRunner()

CONFIG = """
job: eval-test
input:
  adapter: csv
  path: ./rows.csv
  csv: {id_column: sku, text_columns: [title]}
model:
  provider: fake
  name: test-model
  price: {input_per_1m: 1.0, output_per_1m: 4.0}
instructions: Label each row.
fields:
  - {name: category, type: enum, values: [Shoes, Outerwear], escape_value: Other}
  - {name: kids, type: boolean}
  - {name: price, type: number}
  - {name: made, type: date}
  - {name: tags, type: "list[string]"}
  - {name: node, type: string}
batching: {chunk_size: 3}
output: {formats: [csv]}
"""

EVAL = """
eval:
  gold: ./gold.csv
  id_column: sku
  fields: {category: label, kids: kids, price: price, made: made, tags: tags, node: node}
  hierarchy: {node: "-"}
  rename: {category: {Outwear: Outerwear}}
"""

# What the "model" answers per unit.
ANSWERS: dict[str, dict[str, Any]] = {
    "A": {"category": "Shoes", "kids": True, "price": 12.5, "made": "2024-01-31", "tags": ["red", "Leather"],
          "node": "hg-11-7-41"},
    "B": {"category": "Outerwear", "kids": False, "price": 3, "made": "2024-02-01", "tags": [],
          "node": "hg-11-7"},
    "C": {"category": "Other", "kids": None, "price": 7.0, "made": None, "tags": ["x"], "node": "hg-11-8-2"},
    "D": {"category": "Shoes", "kids": False, "price": 1, "made": "2024-03-03", "tags": ["a"],
          "node": "hg-11-7-41-3"},
    "E": {"category": "Shoes", "kids": False, "price": 1, "made": "2024-03-03", "tags": ["a"], "node": None},
}

GOLD = """\
sku,label,kids,price,made,tags,node,note
A,shoes,yes,12.50,2024-01-31,leather; red,hg-11-7-41,anything
B,Outwear,0,3.0,2024-02-01,,hg-11-7-41,
C,Shoes,,7,,x,hg-11-7-41,
D,Shoes,false,1,2024-03-03,a,hg-11-7-41,
E,Shoes,false,1,2024-03-03,a,hg-11,
"""


class TableProvider(FakeProvider):
    """Answers each unit from a table; units missing from it get made-up values of the right type."""

    def __init__(self, answers: Mapping[str, Mapping[str, Any]], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.answers = answers

    async def send(self, request: ChunkRequest) -> ProviderResponse:
        response = await super().send(request)
        if not response.items:
            return response
        properties = request.response_schema["properties"]["items"]["items"]["properties"]
        items = []
        for item in response.items:
            unit_id = request.short_ids[item["id"]]
            values = {**fake_values(properties, item["id"]), **self.answers.get(unit_id, {})}
            items.append({"id": item["id"], **values})
        return ProviderResponse(tuple(items), response.usage, finish_reason="stop")


@pytest.fixture
def job(tmp_path: Path) -> Path:
    ids = ["A", "B", "C", "D", "E", "F"]
    rows = "sku,title\n" + "".join(f"{i},item {i}\n" for i in ids)
    (tmp_path / "rows.csv").write_text(rows, encoding="utf-8")
    (tmp_path / "gold.csv").write_text(GOLD, encoding="utf-8")
    return tmp_path


def write(job: Path, text: str) -> Path:
    path = job / "job.yaml"
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def run_all(config: Path, **kwargs: Any) -> None:
    with Pipeline.from_config(config) as p:
        p.scan()
        p.run(provider=TableProvider(ANSWERS, **kwargs))


def mismatches(path: Path) -> dict[tuple[str, str], dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return {(r["id"], r["field"]): r for r in csv.DictReader(fh)}


def test_scores_each_type_and_writes_the_files(job):
    config = write(job, CONFIG + EVAL)
    run_all(config)
    with Pipeline.from_config(config) as p:
        r = p.eval()

    assert (r.gold_rows, r.scored, r.failed, dict(r.no_result)) == (5, 5, 0, {})
    scores = {f.name: (f.correct, f.scored) for f in r.fields}
    # A: casefold match ("shoes" in the gold); B: renamed gold value; C: "Other" is wrong; D, E: right.
    assert scores["category"] == (4, 5)
    # "yes" / "0" / empty gold (C answered null: right) / "false" twice.
    assert scores["kids"] == (5, 5)
    # 12.50 == 12.5, 3.0 == 3, 7 == 7.0.
    assert scores["price"] == (5, 5)
    assert scores["made"] == (5, 5)
    # Sets, case ignored; B: empty gold and an empty list is right.
    assert scores["tags"] == (5, 5)
    assert scores["node"] == (1, 5)
    assert r.all_right == 1

    found = mismatches(r.mismatches_path)
    assert found[("C", "category")]["kind"] == "wrong"
    assert found[("C", "category")]["needs_review"] == "true"  # the escape value flags the unit
    assert found[("B", "node")]["kind"] == "higher node"
    assert found[("C", "node")]["kind"] == "wrong"
    assert found[("D", "node")]["kind"] == "deeper node"
    assert found[("E", "node")] == {
        "id": "E", "field": "node", "got": "", "want": "hg-11", "kind": "empty", "needs_review": "false"
    }
    assert ("A", "category") not in found
    text = r.report_path.read_text(encoding="utf-8")
    assert "# Accuracy check: eval-test" in text and "### node by level" in text


def test_hierarchy_levels(job):
    config = write(job, CONFIG + EVAL)
    run_all(config)
    with Pipeline.from_config(config) as p:
        node = next(f for f in p.eval().fields if f.name == "node")
    # Gold depths: A-D have 4 levels (hg, 11, 7, 41), E has 2.
    assert node.level_total == [5, 5, 4, 4]
    # Level 1-2: A, B, C, D right, E empty. Level 3: A, B, D (C went to 8). Level 4: A and D.
    assert node.level_correct == [4, 4, 3, 2]
    assert (node.higher, node.deeper) == (1, 1)


def test_review_sheet_and_cost(job):
    config = write(job, CONFIG + EVAL)
    run_all(config)
    with Pipeline.from_config(config) as p:
        r = p.eval()
    # Only C is flagged (escape value). Wrong units: B (node), C, D (node), E (node).
    assert (r.review.flagged, r.review.flagged_right, r.review.unflagged, r.review.unflagged_right) == (1, 0, 4, 1)
    assert (r.review.wrong, r.review.caught) == (4, 1)
    # The fake bills 100 in / 20 out tokens per unit; 1 and 4 USD per 1M tokens.
    assert (r.usage.input_tokens, r.usage.output_tokens) == (500, 100)
    assert r.cost_per_1000().amount == Decimal("0.18")
    assert "about $0.1800 per 1,000 units" in r.summary()


def test_failed_and_missing_units_are_counted_not_scored(job):
    (job / "gold.csv").write_text(GOLD + "Z,Shoes,no,1,2024-01-01,a,hg\n", encoding="utf-8")
    config = write(job, CONFIG + EVAL)
    with Pipeline.from_config(config) as p:
        p.scan()
        p.run(provider=TableProvider(ANSWERS, poison={"B"}), limit=4)  # E stays pending, B fails
    with Pipeline.from_config(config) as p:
        r = p.eval()
    assert (r.gold_rows, r.scored, r.failed) == (6, 3, 1)
    assert dict(r.no_result) == {"pending": 1, "not in the manifest (scan first, or check the id column)": 1}
    found = mismatches(r.mismatches_path)
    assert found[("B", "")]["kind"].startswith("failed: model refused")
    assert found[("E", "")]["kind"] == "no result: pending"


def test_mode_filters_by_run(job):
    config = write(job, CONFIG + EVAL)
    with Pipeline.from_config(config) as p:
        p.scan()
        p.sample(3, provider=TableProvider(ANSWERS))
    with Pipeline.from_config(config) as p:
        assert p.eval(run_mode="full").scored == 0
        sample = p.eval(run_mode="sample")
        sampled = sum(p.store.item(i).run_mode == "sample" for i in "ABCDE")
    assert sampled and sample.scored == sampled and sum(sample.no_result.values()) == 5 - sampled


def test_same_named_columns_are_compared_by_default(job):
    (job / "gold.csv").write_text("sku,category,kids,unrelated\nA,Shoes,true,x\nB,Shoes,false,y\n", encoding="utf-8")
    config = write(job, CONFIG + "eval: {gold: ./gold.csv, id_column: sku}\n")
    run_all(config)
    with Pipeline.from_config(config) as p:
        r = p.eval()
    assert [(f.name, f.correct, f.scored) for f in r.fields] == [("category", 1, 2), ("kids", 2, 2)]


def test_gold_without_eval_section_from_the_command_line(job):
    config = write(job, CONFIG)
    run_all(config)
    with Pipeline.from_config(config) as p:
        with pytest.raises(ConfigError, match="add an `eval` section"):
            p.eval()
        (job / "plain.csv").write_text("sku,kids\nA,true\n", encoding="utf-8")
        r = p.eval(gold=job / "plain.csv", id_column="sku")
    assert r.scored == 1 and r.fields[0].correct == 1


@pytest.mark.parametrize(
    ("gold", "message"),
    [
        ("sku,label,kids\nA,Shoes,maybe\n", "gold value 'maybe' in column kids \\(id A\\) is not a boolean"),
        ("id,label\nA,Shoes\n", "has no id column 'sku'"),
        ("sku,label,kids\nA,Shoes,true\nA,Shoes,true\n", "id 'A' is listed twice"),
        ("sku,label,kids\n", "has no rows"),
    ],
)
def test_bad_gold_file_stops_before_writing(job, gold, message):
    (job / "gold.csv").write_text(gold, encoding="utf-8")
    config = write(job, CONFIG + "eval: {gold: ./gold.csv, id_column: sku, fields: {category: label, kids: kids}}\n")
    run_all(config)
    with Pipeline.from_config(config) as p, pytest.raises(ConfigError, match=message) as e:
        p.eval()
    assert "CONFIG.md#eval" in str(e.value)
    assert not (job / "out" / "eval.md").exists()


def test_gold_column_must_exist(job):
    config = write(job, CONFIG + "eval: {gold: ./gold.csv, id_column: sku, fields: {category: kind}}\n")
    run_all(config)
    with Pipeline.from_config(config) as p, pytest.raises(ConfigError, match="no column\\(s\\) kind"):
        p.eval()


@pytest.mark.parametrize(
    ("section", "message"),
    [
        ("{gold: g.csv, fields: {colour: c}}", "eval.fields: not one of the fields: colour"),
        ("{gold: g.csv, hierarchy: {kids: '-'}}", "eval.hierarchy: 'kids' is boolean"),
        ("{gold: g.csv, hierarchy: {node: ' '}}", "separator is empty or blank"),
        ("{gold: g.csv, encoding: klingon}", "unknown encoding"),
    ],
)
def test_eval_section_is_validated(job, section, message):
    config = write(job, CONFIG + f"eval: {section}\n")
    with pytest.raises(ConfigError, match=message) as e:
        load_raw(config)
    assert "CONFIG.md#eval" in str(e.value)


def test_eval_section_is_not_in_the_config_hash(job):
    with Pipeline.from_config(write(job, CONFIG)) as p:
        before = p.spec.semantic_hash
    with Pipeline.from_config(write(job, CONFIG + EVAL)) as p:
        assert p.spec.semantic_hash == before


def test_cli(job):
    config = write(job, CONFIG + EVAL)
    run_all(config)
    result = runner.invoke(app, ["eval", "-c", str(config)])
    assert result.exit_code == 0, result.output
    assert "category: 4/5 right (80%)" in result.output
    assert "node: 1/5 right (20%); by level L1 80%, L2 80%, L3 75%, L4 50%" in result.output
    assert (job / "out" / "eval.md").exists() and (job / "out" / "eval_mismatches.csv").exists()

    bad = runner.invoke(app, ["eval", "-c", str(config), "--mode", "both"])
    assert bad.exit_code != 0
    assert "accuracy check" not in runner.invoke(app, ["not-included"]).output
