"""docs/CONFIG.md keeps up with the config models: every key and every allowed value is documented in its
section, and every link a config error prints points at a heading that exists."""

from __future__ import annotations

import re
import typing
from pathlib import Path

import pytest
from pydantic import BaseModel

from pileorder.adapters import ADAPTERS
from pileorder.job import raw_models as rm
from pileorder.job.docs import CONFIG_DOC_URL, SECTIONS, section_for
from pileorder.job.loader import load_raw
from pileorder.errors import ConfigError

DOC = Path(__file__).resolve().parents[1] / "docs" / "CONFIG.md"

# Each config model and the section that documents its keys.
MODEL_SECTIONS: dict[type[BaseModel], str] = {
    rm.RawJob: "top-level",
    rm.RawInput: "input",
    rm.RawCsvInput: "inputcsv",
    rm.RawPdfInput: "inputpdf",
    rm.RawPathField: "inputpath_fields",
    rm.RawModel: "model",
    rm.RawPrice: "modelprice",
    rm.RawBatching: "batching",
    rm.RawField: "fields",
    rm.RawExample: "examples",
    rm.RawOutput: "output",
    rm.RawDbOutput: "outputdb",
    rm.RawEval: "eval",
}


def github_slug(heading: str) -> str:
    """GitHub's anchor for a heading: lowercase, punctuation dropped (except `-` and `_`), spaces to `-`."""
    text = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return text.replace(" ", "-")


def sections() -> dict[str, str]:
    """Anchor -> the text under that heading, up to the next heading of any level."""
    out: dict[str, str] = {}
    anchor = None
    for line in DOC.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^#{2,6} (.+)$", line)
        if m:
            anchor = github_slug(m.group(1))
            out[anchor] = ""
        elif anchor is not None:
            out[anchor] += line + "\n"
    return out


def nested_models(model: type[BaseModel]) -> set[type[BaseModel]]:
    found = {model}
    for field in model.model_fields.values():
        for t in _types_in(field.annotation):
            if isinstance(t, type) and issubclass(t, BaseModel) and t not in found:
                found |= nested_models(t)
    return found


def _types_in(annotation: object) -> list[object]:
    args = typing.get_args(annotation)
    if not args:
        return [annotation]
    return [t for a in args for t in _types_in(a)]


def literal_values(annotation: object) -> list[str]:
    if typing.get_origin(annotation) is typing.Literal:
        return [str(v) for v in typing.get_args(annotation)]
    return [v for a in typing.get_args(annotation) for v in literal_values(a)]


def test_every_config_model_has_a_section() -> None:
    assert nested_models(rm.RawJob) == set(MODEL_SECTIONS)


@pytest.mark.parametrize("model", list(MODEL_SECTIONS), ids=lambda m: m.__name__)
def test_every_key_and_value_is_documented(model: type[BaseModel]) -> None:
    text = sections()[MODEL_SECTIONS[model]]
    missing = [f"`{name}`" for name in model.model_fields if f"`{name}`" not in text]
    for name, field in model.model_fields.items():
        missing += [f"{name}: `{v}`" for v in literal_values(field.annotation) if f"`{v}`" not in text]
    assert not missing, f"docs/CONFIG.md section #{MODEL_SECTIONS[model]} does not mention {', '.join(missing)}"


def test_every_adapter_is_documented() -> None:
    text = sections()["input"]
    assert all(f"`{kind}`" in text for kind in ADAPTERS.kinds())


def test_error_links_point_at_existing_headings() -> None:
    anchors = set(sections())
    assert set(SECTIONS.values()) <= anchors
    assert set(MODEL_SECTIONS.values()) <= anchors


def test_links_inside_the_document_resolve() -> None:
    anchors = set(sections())
    links = set(re.findall(r"\]\(#([^)]+)\)", DOC.read_text(encoding="utf-8")))
    assert links and links <= anchors, sorted(links - anchors)


@pytest.mark.parametrize(
    ("loc", "message", "anchor"),
    [
        (("model", "temprature"), "", "model"),
        (("input", "csv", "delimiter"), "", "inputcsv"),
        (("fields", 2, "type"), "", "fields"),
        (("output", "db", "columns", "id"), "", "outputdb"),
        (("model", "price", "input_per_1m"), "", "modelprice"),
        ((), "input.path_fields: 'size' is not one of the fields", "inputpath_fields"),
        ((), "examples[0].output has unknown fields: size", "examples"),
        ((), "output.db.columns: unknown export columns x", "outputdb"),
        ((), "eval.fields: not one of the fields: x", "eval"),
        (("eval", "hierarchy"), "", "eval"),
        ((), "something else", "top-level"),
    ],
)
def test_section_for(loc: tuple[str | int, ...], message: str, anchor: str) -> None:
    assert section_for(loc, message) == anchor


def test_config_error_links_to_its_section(tmp_path: Path) -> None:
    cfg = tmp_path / "job.yaml"
    cfg.write_text(
        "job: t\ninput: {path: ./in, adapter: csv, csv: {id_column: id, text_columns: [a], delimiter: ';;'}}\n"
        "model: {name: m, temprature: 1}\ninstructions: x\nfields: [{name: a, type: string}]\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as e:
        load_raw(cfg)
    message = str(e.value)
    assert f"See {CONFIG_DOC_URL}#inputcsv" in message
    assert f"See {CONFIG_DOC_URL}#model" in message
    assert CONFIG_DOC_URL.startswith("https://github.com/01egP/pileorder/blob/main/")
