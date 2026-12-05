from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pileorder.cli import app
from pileorder.job.compiler import JobCompiler
from pileorder.scaffold import TEMPLATES, init_job, job_name

from .conftest import make_image
from .pdfs import text_pdf_bytes

runner = CliRunner()
REPO = Path(__file__).resolve().parents[1]
COMMON = {"job.yaml", ".env.example", ".gitignore", "NEXT_STEPS.md"}


def _fill_input(job: Path, template: str) -> None:
    """Fake data, so a fresh job can be scanned and sampled without a key."""
    if template == "images":
        make_image(job / "input" / "shoes" / "a.jpg")
        make_image(job / "input" / "bags" / "b.png", "blue")
    elif template == "pdf":
        (job / "input" / "inv-1.pdf").write_bytes(text_pdf_bytes([["INVOICE A-1001", "Acme Ltd", "Total 120.50 EUR"]]))
        (job / "input" / "inv-2.pdf").write_bytes(text_pdf_bytes([["RECEIPT 77", "Shop Co", "Total 9.99 GBP"]]))
    # csv: the template ships input/items.csv with three made-up rows


@pytest.mark.parametrize("template", TEMPLATES)
def test_init_scan_sample_dry_run(tmp_path, template):
    job = tmp_path / "Client Shop"
    result = runner.invoke(app, ["init", str(job), "--template", template])
    assert result.exit_code == 0, result.output
    assert "created  job.yaml" in result.output

    names = {p.relative_to(job).as_posix() for p in job.rglob("*") if p.is_file()}
    assert COMMON <= names
    assert (job / "input").is_dir() and (job / "output").is_dir()
    assert not (job / ".env").exists()
    assert "job: client-shop" in (job / "job.yaml").read_text(encoding="utf-8")
    assert "__" not in (job / "NEXT_STEPS.md").read_text(encoding="utf-8")

    _fill_input(job, template)
    config = str(job / "job.yaml")
    result = runner.invoke(app, ["scan", "-c", config])
    assert result.exit_code == 0, result.output
    assert "new" in result.output and "Found 0" not in result.output
    result = runner.invoke(app, ["sample", "-c", config, "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "would be sent" in result.output


@pytest.mark.parametrize("template", TEMPLATES)
def test_template_config_compiles_with_its_adapter(tmp_path, template):
    init_job(tmp_path, template)
    spec = JobCompiler().compile_file(tmp_path / "job.yaml")
    assert spec.input.adapter == template
    assert spec.output.dir == (tmp_path / "output").resolve()


def test_gitignore_keeps_secrets_state_and_output_out(tmp_path):
    init_job(tmp_path)
    lines = (tmp_path / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {".env", ".pileorder/", "output/"} <= set(lines)
    env_example = (tmp_path / ".env.example").read_text(encoding="utf-8")
    for line in env_example.splitlines():
        if line and not line.startswith("#"):
            assert line.endswith("="), f"a value in .env.example: {line}"


def test_existing_files_are_kept_without_force(tmp_path):
    (tmp_path / "job.yaml").write_text("mine\n", encoding="utf-8")
    (tmp_path / ".env").write_text("OPENAI_API_KEY=sk-mine\n", encoding="utf-8")
    result = runner.invoke(app, ["init", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "kept     job.yaml" in result.output
    assert (tmp_path / "job.yaml").read_text(encoding="utf-8") == "mine\n"
    assert (tmp_path / "NEXT_STEPS.md").is_file()  # the missing ones are still written

    result = runner.invoke(app, ["init", str(tmp_path), "--force"])
    assert result.exit_code == 0, result.output
    assert "replaced job.yaml" in result.output
    assert (tmp_path / "job.yaml").read_text(encoding="utf-8") != "mine\n"
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "OPENAI_API_KEY=sk-mine\n"  # never touched


def test_unknown_template(tmp_path):
    result = runner.invoke(app, ["init", str(tmp_path), "-t", "xlsx"])
    assert result.exit_code == 2
    assert "unknown template 'xlsx'. Available: images, pdf, csv" in result.output
    assert not any(tmp_path.iterdir())


def test_a_file_where_a_folder_goes(tmp_path):
    (tmp_path / "input").write_text("", encoding="utf-8")
    result = runner.invoke(app, ["init", str(tmp_path)])
    assert result.exit_code == 2
    assert "init needs a folder there" in result.output
    assert not (tmp_path / "job.yaml").exists()  # nothing written

    target = tmp_path / "job.txt"
    target.write_text("", encoding="utf-8")
    result = runner.invoke(app, ["init", str(target)])
    assert result.exit_code == 2
    assert "is a file, not a folder" in result.output


@pytest.mark.parametrize(
    ("folder", "name"), [("My_Shop 2026", "my-shop-2026"), ("catalog", "catalog"), ("___", "my-job")]
)
def test_job_name_from_folder(tmp_path, folder, name):
    assert job_name(tmp_path / folder) == name


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv to build the wheel")
def test_templates_are_in_the_wheel(tmp_path):
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path), str(REPO)], check=True, capture_output=True
    )
    (wheel,) = tmp_path.glob("pileorder-*.whl")
    names = set(zipfile.ZipFile(wheel).namelist())
    base = "pileorder/data/templates/"
    expected = {f"{base}common/{n}" for n in ("gitignore", "env.example", "NEXT_STEPS.md")}
    expected |= {f"{base}{t}/job.yaml" for t in TEMPLATES} | {f"{base}csv/input/items.csv"}
    assert expected <= names, sorted(expected - names)
