from __future__ import annotations

from typer.testing import CliRunner

from pileorder.cli import app

from .conftest import BASE_CONFIG, make_image

runner = CliRunner()


def test_scan_and_status(write_config, job_dir):
    make_image(job_dir / "data" / "a.jpg")
    make_image(job_dir / "data" / "b.jpg", "blue")
    config = write_config()

    result = runner.invoke(app, ["scan", "-c", str(config)])
    assert result.exit_code == 0, result.output
    assert "Found 2 units: 2 new" in result.output

    result = runner.invoke(app, ["status", "-c", str(config)])
    assert result.exit_code == 0
    assert "pending: 2" in result.output


def test_config_error_is_a_clean_message(write_config):
    config = write_config(BASE_CONFIG.replace("  name: test-model", "  name: test-model\n  colour: red"))
    result = runner.invoke(app, ["scan", "-c", str(config)])
    assert result.exit_code == 2
    assert "model.colour: unknown key" in result.output
    assert "Traceback" not in result.output


def test_missing_config_file(tmp_path):
    result = runner.invoke(app, ["scan", "-c", str(tmp_path / "nope.yaml")])
    assert result.exit_code == 2
    assert "config file not found" in result.output


def test_planned_command_names_its_milestone():
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 3
    assert "planned for version 0.3" in result.output


def test_not_included_lists_planned_features():
    result = runner.invoke(app, ["not-included"])
    assert result.exit_code == 0
    for text in ("Batch API mode", "HTML report"):
        assert text in result.output
    for text in ("spreadsheet rows", "review sheet", "database export"):  # built already
        assert text not in result.output
