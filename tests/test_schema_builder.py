from __future__ import annotations

from pileorder.job import JobCompiler

from .conftest import BASE_CONFIG


def item_schema(write_config, text=BASE_CONFIG):
    spec = JobCompiler().compile_file(write_config(text))
    schema = spec.response_schema
    assert schema["required"] == ["items"]
    assert schema["additionalProperties"] is False
    return schema["properties"]["items"]["items"]


def test_every_key_is_required_and_no_extras(write_config):
    item = item_schema(write_config)
    assert item["required"] == ["id", "title", "category", "color", "tags"]
    assert item["additionalProperties"] is False


def test_optional_fields_are_nullable(write_config):
    props = item_schema(write_config)["properties"]
    assert props["title"]["type"] == "string"
    assert props["color"]["type"] == ["string", "null"]
    assert props["tags"]["type"] == ["array", "null"]
    assert props["tags"]["items"] == {"type": "string"}


def test_short_enum_in_schema_with_escape_value(write_config):
    category = item_schema(write_config)["properties"]["category"]
    assert category["enum"] == ["Shoes", "Bags", "Hats", "Other"]
    assert "Other" in category["description"]


def test_escape_value_already_in_list_is_not_repeated(write_config, job_dir):
    (job_dir / "categories.txt").write_text("Shoes\nOther\n", encoding="utf-8")
    assert item_schema(write_config)["properties"]["category"]["enum"] == ["Shoes", "Other"]


def test_optional_enum_allows_null(write_config):
    text = BASE_CONFIG.replace(
        "    type: enum\n    required: true", "    type: enum\n    required: false"
    )
    category = item_schema(write_config, text)["properties"]["category"]
    assert category["type"] == ["string", "null"]
    assert category["enum"][-1] is None


def test_long_enum_is_a_plain_string(write_config):
    text = BASE_CONFIG.replace("values_file: ./categories.txt", "values_file: ./categories.txt\n    in_schema: 'no'")
    category = item_schema(write_config, text)["properties"]["category"]
    assert category["type"] == "string"
    assert "enum" not in category
    assert "list in the instructions" in category["description"]


def test_date_field_has_format_hint(write_config):
    text = BASE_CONFIG + "  - name: made\n    type: date\n    required: true\n"
    made = item_schema(write_config, text)["properties"]["made"]
    assert made["type"] == "string"
    assert "YYYY-MM-DD" in made["description"]
