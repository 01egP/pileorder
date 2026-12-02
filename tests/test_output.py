"""The output stage end to end with the fake provider: checks in the run, export files, cost, sample report."""

from __future__ import annotations

import csv
import json
import os
from dataclasses import replace
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from pileorder.app import Pipeline
from pileorder.cli import app
from pileorder.env import env_files, load_env_file
from pileorder.job import JobCompiler
from pileorder.job.prices import packaged_price
from pileorder.models import ChunkRequest, Price, ProviderResponse, Usage
from pileorder.providers import FakeProvider
from pileorder.report import CostEstimator

from .conftest import BASE_CONFIG, make_image

runner = CliRunner()

FAKE = BASE_CONFIG.replace("provider: openai", "provider: fake").replace("max_words: 6", "max_words: 1") + """
batching:
  chunk_size: 3
  concurrency: 2
output:
  formats: [csv, json, jsonl]
"""


def _price_config(text: str) -> str:
    return text.replace("  name: test-model", "  name: test-model\n  price: {input_per_1m: 1.0, output_per_1m: 4.0}")


@pytest.fixture
def images(job_dir) -> list[str]:
    for i in range(7):
        make_image(job_dir / "data" / f"p{i}.png", (i * 30, 10, 10))
    return [f"p{i}.png" for i in range(7)]


@pytest.fixture
def pipeline(write_config, images):
    with Pipeline.from_config(write_config(_price_config(FAKE))) as p:
        p.scan()
        yield p


def test_checks_run_inside_the_run_and_flag_units_for_review(pipeline, images):
    # The fake answers "title u1" (two words) and the config allows one: every unit needs review, none retried.
    result = pipeline.run(provider=FakeProvider())
    assert (result.done, result.failed, result.needs_review) == (7, 0, 7)
    item = pipeline.store.item(images[0])
    assert item.status == "done" and item.attempts == 1 and item.needs_review
    assert item.check_failures == [
        {"field": "title", "value": "title u1", "reason": "2 words, at most 1 allowed", "suggestion": None}
    ]


def test_export_writes_one_row_per_unit_in_every_format(pipeline, images):
    pipeline.run(provider=FakeProvider())
    paths = pipeline.export()
    assert [p.name for p in paths] == ["results.csv", "results.json", "results.jsonl"]

    with paths[0].open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["id"] for r in rows] == sorted(images)
    fields = ["title", "category", "color", "tags"]
    assert list(rows[0]) == ["id", "status", *fields, "needs_review", "review_reasons", "error"]
    assert rows[0]["category"] == "Shoes" and rows[0]["needs_review"] == "true"
    assert rows[0]["review_reasons"] == "title: 2 words, at most 1 allowed"

    data = json.loads(paths[1].read_text(encoding="utf-8"))
    assert len(data) == 7 and data[0]["tags"] == ["tags u1"] and data[0]["error"] is None
    lines = paths[2].read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["id"] for line in lines] == sorted(images)


def test_export_includes_failed_units_with_the_reason_and_joins_lists(pipeline, images):
    pipeline.run(provider=FakeProvider(poison=[images[2]]))
    (path,) = pipeline.export(["csv"])
    rows = {r["id"]: r for r in csv.DictReader(path.open(encoding="utf-8", newline=""))}
    failed = rows[images[2]]
    assert failed["status"] == "failed" and failed["title"] == "" and failed["error"].startswith("model refused")
    assert rows[images[0]]["status"] == "done"


def test_export_of_an_empty_manifest_writes_headers_only(pipeline):
    (path,) = pipeline.export(["csv"])
    assert path.read_text(encoding="utf-8").splitlines() == [
        "id,status,title,category,color,tags,needs_review,review_reasons,error"
    ]
    (path,) = pipeline.export(["json"])
    assert json.loads(path.read_text(encoding="utf-8")) == []


def test_export_rejects_a_planned_format_before_writing(pipeline):
    from pileorder.errors import NotYetAvailable

    with pytest.raises(NotYetAvailable, match="planned for M2"):
        pipeline.export(["csv", "db"])
    assert not (pipeline.spec.output.dir / "results.csv").exists()


class _ShoeProvider(FakeProvider):
    """The fake, but the first unit of every request answers the category 'Shoe' (not in the list)."""

    async def send(self, request: ChunkRequest) -> ProviderResponse:
        response = await super().send(request)
        if not response.items:
            return response
        first = {**response.items[0], "category": "Shoe"}
        return replace(response, items=(first, *response.items[1:]))


def _review_rows(path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def test_review_sheet_has_a_line_per_failed_check_and_per_failed_unit(write_config, images):
    # The list is checked locally (not in the schema), so 'Shoe' reaches the check and gets a suggestion.
    local_list = "values_file: ./categories.txt\n    in_schema: 'no'"
    text = _price_config(FAKE).replace("values_file: ./categories.txt", local_list)
    with Pipeline.from_config(write_config(text)) as p:
        p.scan()
        p.run(provider=_ShoeProvider(poison={images[1]}))
        (path,) = p.export(["review"])
    assert path.name == "review.csv"
    rows = _review_rows(path)
    assert list(rows[0]) == ["id", "source", "field", "value", "reason", "suggestion"]
    assert [r["id"] for r in rows if r["field"] == "title"] == [i for i in images if i != images[1]]
    [failed] = [r for r in rows if r["id"] == images[1]]
    assert failed["source"] == images[1] and failed["field"] == "" and failed["reason"].startswith("failed: ")
    shoe = [r for r in rows if r["field"] == "category" and r["value"] == "Shoe"]
    assert shoe and all(r["suggestion"] == "Shoes" for r in shoe)
    assert all(r["reason"] for r in rows)


def test_review_sheet_is_empty_when_nothing_needs_a_look(write_config, images):
    with Pipeline.from_config(write_config(FAKE.replace("max_words: 1", "max_words: 6"))) as p:
        p.scan()
        p.run(provider=FakeProvider())
        (path,) = p.export(["review"])
    assert path.read_text(encoding="utf-8").splitlines() == ["id,source,field,value,reason,suggestion"]


def test_run_result_carries_the_cost_from_the_config_price(pipeline):
    result = pipeline.run(provider=FakeProvider())
    # fake usage: 100 in / 20 out tokens per unit; price 1 / 4 USD per 1M
    assert result.cost.amount == Decimal(7 * 100 * 1 + 7 * 20 * 4) / Decimal(1_000_000)
    usage, cost = pipeline.spent()
    assert usage == Usage(700, 140) and cost.amount == result.cost.amount


def test_sample_report_has_cost_per_unit_projection_and_problems(pipeline):
    result = pipeline.sample(3, provider=FakeProvider())
    path = pipeline.report(result)
    text = path.read_text(encoding="utf-8")

    assert path.name == "report.md"
    assert "Units processed: 3 — 3 done (3 need review), 0 failed" in text
    assert "Per unit (measured): $0.000180" in text  # (100 × 1 + 20 × 4) / 1M
    assert "Units still to process: 4" in text
    assert "Estimated cost: $0.000720" in text
    assert "Per 1,000 units: $0.1800" in text
    assert "`title`: 3 unit(s) need review" in text
    assert "| p" in text and "**review**" in text
    assert "## Config used" in text and "max_words: 1" in text


def test_report_without_a_price_says_so(write_config, images):
    with Pipeline.from_config(write_config(FAKE)) as p:
        p.scan()
        text = p.report(p.sample(2, provider=FakeProvider())).read_text(encoding="utf-8")
    assert "no price known for model 'test-model'" in text
    assert "Estimated cost" not in text


def test_packaged_prices_cover_dated_model_names():
    price = packaged_price("openai", "gpt-6-luna-2026-05-18")
    assert price == packaged_price("openai", "gpt-6-luna")
    assert price.input_per_1m == Decimal("0.10") and price.output_per_1m == Decimal("0.50")
    assert price.source == "packaged table" and price.as_of
    assert packaged_price("openai", "no-such-model") is None


def test_config_price_overrides_the_table_and_is_not_in_the_hash(write_config):
    plain = JobCompiler().compile_file(write_config(BASE_CONFIG))
    priced = JobCompiler().compile_file(write_config(_price_config(BASE_CONFIG), name="priced.yaml"))
    assert priced.model.price == Price(Decimal("1.0"), Decimal("4.0"), source="config")
    assert plain.model.price is None  # test-model is not in the table
    assert priced.semantic_hash == plain.semantic_hash


def test_cost_estimator():
    est = CostEstimator(Price(Decimal("0.15"), Decimal("0.60"), as_of="2025-08"))
    assert est.cost(Usage(1_000_000, 500_000)).amount == Decimal("0.45")
    assert CostEstimator(None).cost(Usage(10, 10)) is None


def test_env_file_sets_missing_variables_only(tmp_path, monkeypatch):
    monkeypatch.delenv("PILEORDER_TEST_A", raising=False)
    monkeypatch.setenv("PILEORDER_TEST_B", "kept")
    env = tmp_path / ".env"
    env.write_text('# comment\nPILEORDER_TEST_A="one"\nexport PILEORDER_TEST_B=two\nEMPTY=\n', encoding="utf-8")
    assert load_env_file(env) == ["PILEORDER_TEST_A"]
    assert os.environ["PILEORDER_TEST_A"] == "one" and os.environ["PILEORDER_TEST_B"] == "kept"
    monkeypatch.delenv("PILEORDER_TEST_A")


def test_env_files_walk_up_to_the_repository_root(tmp_path):
    repo = tmp_path / "repo"
    job = repo / "examples" / "shop"
    job.mkdir(parents=True)
    (repo / ".git").mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert env_files(job, elsewhere) == [
        job / ".env",
        repo / "examples" / ".env",
        repo / ".env",  # the root: one .env for every job in the repository
        elsewhere / ".env",
    ]
    assert env_files(job, repo) == [job / ".env", repo / "examples" / ".env", repo / ".env"]


def test_env_files_outside_a_repository_stay_in_the_config_folder(tmp_path):
    job = tmp_path / "a" / "b"
    job.mkdir(parents=True)
    assert env_files(job, job) == [job / ".env"]  # no walk up to a home folder's .env


def test_root_env_serves_a_job_in_a_subfolder(tmp_path, monkeypatch):
    monkeypatch.delenv("PILEORDER_TEST_ROOT", raising=False)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".env").write_text("PILEORDER_TEST_ROOT=root\n", encoding="utf-8")
    job = tmp_path / "examples" / "shop"
    job.mkdir(parents=True)
    (job / ".env").write_text("PILEORDER_TEST_ROOT=near\n", encoding="utf-8")
    for env in env_files(job, tmp_path):
        load_env_file(env)
    assert os.environ["PILEORDER_TEST_ROOT"] == "near"  # the nearest file wins
    monkeypatch.delenv("PILEORDER_TEST_ROOT")


def test_cli_sample_run_export(write_config, images, job_dir):
    config = str(write_config(_price_config(FAKE)))
    assert runner.invoke(app, ["scan", "-c", config]).exit_code == 0

    result = runner.invoke(app, ["sample", "-c", config, "--n", "3"])
    assert result.exit_code == 0, result.output
    assert "sample run: 3 done" in result.output and "Report:" in result.output
    assert (job_dir / "out" / "report.md").is_file()

    result = runner.invoke(app, ["run", "-c", config])
    assert result.exit_code == 0, result.output
    assert "full run: 4 done" in result.output  # the sample's 3 are reused, not paid twice
    assert "Next: pileorder export" in result.output

    result = runner.invoke(app, ["export", "-c", config, "--format", "csv,jsonl"])
    assert result.exit_code == 0, result.output
    assert "results.csv" in result.output and "results.jsonl" in result.output
    assert len((job_dir / "out" / "results.csv").read_text(encoding="utf-8").splitlines()) == 8

    result = runner.invoke(app, ["status", "-c", config])
    assert "done: 7" in result.output and "spent so far: 700 in / 140 out tokens, cost" in result.output


def test_cli_dry_run_estimates_without_a_key(write_config, images, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    config = str(write_config(BASE_CONFIG))  # provider: openai
    runner.invoke(app, ["scan", "-c", config])
    result = runner.invoke(app, ["sample", "-c", config, "--n", "3", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "sample dry run: 1 requests would be sent" in result.output
    assert "Report:" not in result.output


def test_cli_run_without_a_key_is_a_clean_error(write_config, images, monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # no .env in the working directory
    config = str(write_config(BASE_CONFIG))
    runner.invoke(app, ["scan", "-c", config])
    result = runner.invoke(app, ["run", "-c", config])
    assert result.exit_code == 2
    assert "OPENAI_API_KEY is not set" in result.output and "Traceback" not in result.output


def test_cli_second_run_says_there_is_nothing_to_do(write_config, images):
    config = str(write_config(FAKE))
    runner.invoke(app, ["scan", "-c", config])
    assert runner.invoke(app, ["run", "-c", config]).exit_code == 0
    result = runner.invoke(app, ["run", "-c", config])
    assert result.exit_code == 0 and "Nothing to process" in result.output


def test_report_when_the_sample_covered_every_unit(pipeline):
    text = pipeline.report(pipeline.sample(7, provider=FakeProvider())).read_text(encoding="utf-8")
    assert "Nothing left to process: the sample covered every unit." in text
    assert "Units still to process" not in text and "Estimated cost" not in text and "Estimated time" not in text
    assert "Per 1,000 units: $0.1800" in text
