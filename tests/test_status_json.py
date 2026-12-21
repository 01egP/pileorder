"""`status --json`: the keys are a public contract for scripts and schedulers. Add keys, never rename them."""

from __future__ import annotations

import json
from decimal import Decimal

from typer.testing import CliRunner

from pileorder import __version__
from pileorder.cli import app
from pileorder.providers.fake import INPUT_TOKENS_PER_UNIT, OUTPUT_TOKENS_PER_UNIT

from .conftest import BASE_CONFIG, make_image

runner = CliRunner()

CONFIG = BASE_CONFIG.replace("provider: openai", "provider: fake") + """
batching:
  chunk_size: 2
output:
  formats: [csv]
"""
PRICED = CONFIG.replace("  name: test-model", "  name: test-model\n  price: {input_per_1m: 0.15, output_per_1m: 0.6}")

TOP_KEYS = {"pileorder_version", "counts", "spent", "last_run", "undelivered"}
COUNT_KEYS = {"pending", "done", "failed", "skipped", "submitted", "duplicates"}
SPENT_KEYS = {"input_tokens", "output_tokens", "cost_usd", "prices_as_of"}
RUN_KEYS = {
    "id", "mode", "started_at", "finished_at", "done", "failed", "needs_review",
    "input_tokens", "output_tokens", "cost_usd",
}
UNDELIVERED_KEYS = {"results", "removed", "since_delivery"}


def _status(config: str) -> dict:
    result = runner.invoke(app, ["status", "-c", config, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _job(write_config, job_dir, text: str, n: int = 3) -> str:
    for i in range(n):
        make_image(job_dir / "data" / f"p{i}.png", (i * 40, 10, 10))
    config = str(write_config(text))
    assert runner.invoke(app, ["scan", "-c", config]).exit_code == 0
    return config


def test_contract_before_any_run(write_config, job_dir):
    doc = _status(_job(write_config, job_dir, CONFIG))

    assert set(doc) == TOP_KEYS
    assert doc["pileorder_version"] == __version__
    assert set(doc["counts"]) == COUNT_KEYS
    assert doc["counts"]["pending"] == 3
    assert doc["spent"] == {"input_tokens": 0, "output_tokens": 0, "cost_usd": None, "prices_as_of": None}
    assert doc["last_run"] is None
    assert doc["undelivered"] == {"results": 0, "removed": 0, "since_delivery": None}


def test_contract_after_a_priced_run_and_a_delivery(write_config, job_dir):
    config = _job(write_config, job_dir, PRICED)
    assert runner.invoke(app, ["run", "-c", config]).exit_code == 0

    doc = _status(config)
    assert set(doc) == TOP_KEYS and set(doc["spent"]) == SPENT_KEYS
    assert set(doc["last_run"]) == RUN_KEYS and set(doc["undelivered"]) == UNDELIVERED_KEYS

    tokens_in, tokens_out = 3 * INPUT_TOKENS_PER_UNIT, 3 * OUTPUT_TOKENS_PER_UNIT
    expected = (Decimal(tokens_in) * Decimal("0.15") + Decimal(tokens_out) * Decimal("0.6")) / Decimal(1_000_000)
    spent = doc["spent"]
    assert (spent["input_tokens"], spent["output_tokens"]) == (tokens_in, tokens_out)
    assert isinstance(spent["cost_usd"], str) and Decimal(spent["cost_usd"]) == expected
    assert "E" not in spent["cost_usd"]  # plain decimal, never exponent notation

    run = doc["last_run"]
    assert (run["id"], run["mode"], run["done"], run["failed"]) == (1, "full", 3, 0)
    assert run["finished_at"] is not None
    assert Decimal(run["cost_usd"]) == expected
    assert doc["counts"]["done"] == 3
    assert doc["undelivered"] == {"results": 3, "removed": 0, "since_delivery": None}

    assert runner.invoke(app, ["export", "-c", config, "--new"]).exit_code == 0
    assert _status(config)["undelivered"] == {"results": 0, "removed": 0, "since_delivery": 1}


def test_unknown_price_is_null_not_zero(write_config, job_dir):
    config = _job(write_config, job_dir, CONFIG)
    assert runner.invoke(app, ["run", "-c", config]).exit_code == 0

    doc = _status(config)
    assert doc["spent"]["input_tokens"] > 0
    assert doc["spent"]["cost_usd"] is None and doc["last_run"]["cost_usd"] is None


def test_error_goes_to_stderr_with_the_exit_code(tmp_path):
    result = runner.invoke(app, ["status", "-c", str(tmp_path / "nope.yaml"), "--json"])
    assert result.exit_code == 2
    assert "config file not found" in result.output
