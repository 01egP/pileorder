from __future__ import annotations

import pytest

from pileorder.errors import ConfigError, NotYetAvailable
from pileorder.job import JobCompiler
from pileorder.models import FieldType, GroupBy, PathHint

from .conftest import BASE_CONFIG


def compile_text(write_config, text=BASE_CONFIG):
    return JobCompiler().compile_file(write_config(text))


def test_compiles_base_config(write_config, job_dir):
    spec = compile_text(write_config)
    assert spec.job == "test-job"
    assert spec.input.path == (job_dir / "data").resolve()
    assert spec.output.dir == (job_dir / "out").resolve()
    assert spec.manifest_path == (job_dir / ".pileorder" / "manifest.sqlite").resolve()
    assert spec.input.max_file_bytes == 20 * 1024 * 1024
    assert [f.name for f in spec.fields] == ["title", "category", "color", "tags"]
    assert spec.field("tags").type is FieldType.LIST_STRING
    assert len(spec.semantic_hash) == 64


def test_enum_values_loaded_from_file_with_comments_and_blanks(write_config):
    enum = compile_text(write_config).field("category").enum
    assert enum.values == ("Shoes", "Bags", "Hats")
    assert enum.in_schema is True
    assert enum.escape_value == "Other"
    assert enum.lookup["shoes"] == "Shoes"


def test_long_enum_goes_out_of_schema(write_config, job_dir):
    (job_dir / "categories.txt").write_text("\n".join(f"Cat {i}" for i in range(150)), encoding="utf-8")
    enum = compile_text(write_config).field("category").enum
    assert enum.in_schema is False


def test_in_schema_can_be_forced(write_config):
    text = BASE_CONFIG.replace("values_file: ./categories.txt", "values_file: ./categories.txt\n    in_schema: 'no'")
    assert compile_text(write_config, text).field("category").enum.in_schema is False


def test_enum_values_differing_only_in_case_are_rejected(write_config, job_dir):
    (job_dir / "categories.txt").write_text("Shoes\nshoes\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="differ only in case"):
        compile_text(write_config)


def test_missing_values_file(write_config, job_dir):
    (job_dir / "categories.txt").unlink()
    with pytest.raises(ConfigError, match="cannot read values_file"):
        compile_text(write_config)


def test_unknown_key_is_reported_with_its_location(write_config):
    text = BASE_CONFIG.replace("  name: test-model", "  name: test-model\n  temprature: 0")
    with pytest.raises(ConfigError, match=r"model\.temprature: unknown key"):
        compile_text(write_config, text)


@pytest.mark.parametrize(
    ("field_yaml", "message"),
    [
        ("  - name: Bad Name\n    type: string", "lowercase letters"),
        ("  - name: id\n    type: string", "reserved"),
        ("  - name: kind\n    type: enum", "needs `values` or `values_file`"),
        ("  - name: size\n    type: string\n    values: [S, M]", "only for enum fields"),
        ("  - name: count\n    type: integer\n    max_items: 3", "only for list"),
        ("  - name: code\n    type: string\n    regex: '([a-z'", "invalid regex"),
        ("  - name: title\n    type: string", "duplicate field names: title"),
    ],
)
def test_bad_field_definitions(write_config, field_yaml, message):
    with pytest.raises(ConfigError, match=message):
        compile_text(write_config, BASE_CONFIG + field_yaml + "\n")


def test_example_with_unknown_field_is_rejected(write_config):
    text = BASE_CONFIG + "examples:\n  - input_hint: a red hat\n    output: {title: Red hat, size: L}\n"
    with pytest.raises(ConfigError, match="unknown fields: size"):
        compile_text(write_config, text)


def with_input(snippet: str) -> str:
    return BASE_CONFIG.replace("  path: ./data", "  path: ./data\n" + snippet)


def test_grouping_and_path_options_compile(write_config):
    text = with_input(
        "  group_by: regex\n"
        "  group_regex: '^(?P<key>[A-Z]+)_\\d+'\n"
        "  max_images_per_unit: 3\n"
        "  path_hint: parents\n"
        "  path_hint_depth: 2\n"
        "  path_fields:\n"
        "    - {field: color, regex: '^(?P<value>[^/]+)/'}\n"
    )
    spec = compile_text(write_config, text)
    assert spec.input.group_by is GroupBy.REGEX and spec.input.group_regex.pattern.startswith("^(?P<key>")
    assert spec.input.max_images_per_unit == 3
    assert (spec.input.path_hint, spec.input.path_hint_depth) == (PathHint.PARENTS, 2)
    assert [f.name for f in spec.path_fields] == ["color"]
    assert "color" not in [f.name for f in spec.model_fields]
    item = spec.response_schema["properties"]["items"]["items"]
    assert "color" not in item["properties"] and "color" not in item["required"]
    assert spec.uses_path


def test_defaults_keep_one_file_per_unit(write_config):
    spec = compile_text(write_config)
    assert spec.input.group_by is GroupBy.NONE and spec.input.path_hint is PathHint.NONE
    assert spec.model_fields == spec.fields and not spec.uses_path


@pytest.mark.parametrize(
    ("snippet", "message"),
    [
        ("  group_by: regex", "needs `group_regex`"),
        ("  group_by: regex\n  group_regex: '^(\\w+)_'", "named group `key`"),
        ("  group_by: regex\n  group_regex: '(['", "invalid regex"),
        ("  group_regex: '(?P<key>x)'", "only for group_by: regex"),
        ("  max_images_per_unit: 2", "needs group_by"),
        ("  path_hint_depth: 2", "only for path_hint: parents"),
        ("  path_fields:\n    - {field: color, regex: '(x)'}", "named group `value`"),
        ("  path_fields:\n    - {field: size, regex: '(?P<value>x)'}", "'size' is not one of the fields"),
        ("  path_fields:\n    - {field: tags, regex: '(?P<value>x)'}", "can fill only"),
        (
            "  path_fields:\n    - {field: color, regex: '(?P<value>x)'}\n    - {field: color, regex: '(?P<value>y)'}",
            "listed twice",
        ),
    ],
)
def test_bad_grouping_and_path_options(write_config, snippet, message):
    with pytest.raises(ConfigError, match=message):
        compile_text(write_config, with_input(snippet))


def test_every_field_from_the_path_is_rejected(write_config):
    text = """
job: t
input:
  path: ./data
  path_fields:
    - {field: brand, regex: '(?P<value>[^/]+)/'}
model: {name: test-model}
instructions: x
fields:
  - {name: brand, type: string}
"""
    with pytest.raises(ConfigError, match="at least one field must be left to the model"):
        compile_text(write_config, text)


def test_batch_mode_is_planned(write_config):
    with pytest.raises(NotYetAvailable, match="a later version"):
        compile_text(write_config, BASE_CONFIG + "batching:\n  mode: batch\n")


# --- semantic hash ----------------------------------------------------------------------------------------


def test_hash_ignores_output_concurrency_and_paths(write_config):
    base = compile_text(write_config).semantic_hash
    text = (
        BASE_CONFIG.replace("  path: ./data", "  path: ./elsewhere")
        + "batching:\n  concurrency: 9\n  chunk_size: 3\noutput:\n  dir: ./results\n  formats: [jsonl]\n"
    )
    assert compile_text(write_config, text).semantic_hash == base


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Label each photo.", "Label each photo carefully."),
        ("name: test-model", "name: other-model"),
        ("max_words: 6", "max_words: 7"),
    ],
)
def test_hash_changes_with_what_the_model_sees(write_config, old, new):
    base = compile_text(write_config).semantic_hash
    assert compile_text(write_config, BASE_CONFIG.replace(old, new)).semantic_hash != base


def test_hash_follows_enum_file_content_not_its_path(write_config, job_dir):
    base = compile_text(write_config).semantic_hash
    (job_dir / "cats2.txt").write_text((job_dir / "categories.txt").read_text(), encoding="utf-8")
    moved = BASE_CONFIG.replace("./categories.txt", "./cats2.txt")
    assert compile_text(write_config, moved).semantic_hash == base

    (job_dir / "categories.txt").write_text("Shoes\nBags\nHats\nScarves\n", encoding="utf-8")
    assert compile_text(write_config).semantic_hash != base


def test_examples_with_yaml_dates_hash_fine(write_config):
    text = BASE_CONFIG + (
        "  - name: made\n    type: date\n"
        "examples:\n  - input_hint: an old hat\n    output: {title: Old hat, made: 2020-01-02}\n"
    )
    assert compile_text(write_config, text).semantic_hash


def test_model_options_are_unset_by_default_and_reasoning_effort_changes_the_hash(write_config):
    plain = JobCompiler().compile_file(write_config(BASE_CONFIG))
    text = BASE_CONFIG.replace("  name: test-model", "  name: test-model\n  reasoning_effort: low")
    low = JobCompiler().compile_file(write_config(text, "low.yaml"))
    assert plain.model.temperature is None and plain.model.reasoning_effort is None
    assert low.model.reasoning_effort == "low"
    assert low.semantic_hash != plain.semantic_hash
