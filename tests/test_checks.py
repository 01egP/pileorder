"""Field checks: required, formats, enum normalisation and suggestions, limits, regex."""

from __future__ import annotations

import re
from types import MappingProxyType

import pytest

from pileorder.checks import EnumCheck, LimitsCheck, RegexCheck, RequiredCheck, TypeCheck, build_checks
from pileorder.job import JobCompiler
from pileorder.models import EnumSpec, FieldSpec, FieldType


def _enum_field(*values: str) -> FieldSpec:
    enum = EnumSpec(values, "Other", True, MappingProxyType({v.casefold(): v for v in values}))
    return FieldSpec("category", FieldType.ENUM, required=True, enum=enum)


@pytest.mark.parametrize("value", [None, "", "   ", []])
def test_required_flags_empty_values(value):
    f = FieldSpec("title", FieldType.STRING, required=True)
    assert RequiredCheck().check(f, value).reason == "required value is empty"


def test_required_passes_a_value_and_ignores_optional_fields():
    assert RequiredCheck().check(FieldSpec("title", FieldType.STRING, required=True), "Boot") is None
    assert not RequiredCheck().applies_to(FieldSpec("color", FieldType.STRING))


@pytest.mark.parametrize(
    ("value", "ok"),
    [("2024-02-29", True), ("2023-02-29", False), ("20240101", False), ("2024-W01-1", False), ("soon", False)],
)
def test_date_must_be_a_real_yyyy_mm_dd_day(value, ok):
    failure = TypeCheck().check(FieldSpec("made", FieldType.DATE), value)
    assert (failure is None) is ok


def test_optional_null_passes_the_format_check():
    assert TypeCheck().check(FieldSpec("made", FieldType.DATE), None) is None


@pytest.mark.parametrize("value", ["Shoes", "  shoes ", "SHOES"])
def test_enum_matches_after_trim_and_casefold(value):
    assert EnumCheck().check(_enum_field("Shoes", "Bags"), value) is None


def test_enum_miss_suggests_the_closest_value_without_replacing_it():
    failure = EnumCheck().check(_enum_field("Shoes", "Bags", "Hats"), "Shoe")
    assert failure.value == "Shoe"
    assert failure.reason == "not in the list of allowed values"
    assert failure.suggestion == "Shoes"


def test_enum_miss_with_nothing_close_has_no_suggestion():
    assert EnumCheck().check(_enum_field("Shoes", "Bags"), "Umbrella").suggestion is None


def test_enum_escape_value_goes_to_review():
    failure = EnumCheck().check(_enum_field("Shoes"), "other")
    assert failure.reason == "no allowed value fits (escape value)"


def test_limits_words_items_and_length():
    words = FieldSpec("title", FieldType.STRING, max_words=3, max_length=16)
    assert LimitsCheck().check(words, "red leather boot") is None
    assert LimitsCheck().check(words, "red leather ankle boot").reason == "4 words, at most 3 allowed"
    assert LimitsCheck().check(words, "extraordinarily-long").reason == "20 characters, at most 16 allowed"

    tags = FieldSpec("tags", FieldType.LIST_STRING, max_items=2, max_words=1)
    assert LimitsCheck().check(tags, ["red", "boot"]) is None
    assert LimitsCheck().check(tags, ["a", "b", "c"]).reason == "3 items, at most 2 allowed"
    assert LimitsCheck().check(tags, ["red", "ankle boot"]).reason == "2 words, at most 1 allowed"


def test_regex_must_match_the_whole_value_and_each_list_item():
    sku = FieldSpec("sku", FieldType.STRING, pattern=re.compile(r"[A-Z]{2}-\d{3}"))
    assert RegexCheck().check(sku, "AB-123") is None
    assert RegexCheck().check(sku, "AB-1234") is not None
    codes = FieldSpec("codes", FieldType.LIST_STRING, pattern=re.compile(r"\d+"))
    assert RegexCheck().check(codes, ["1", "x"]) is not None


def test_build_checks_picks_checks_per_field(write_config):
    spec = JobCompiler().compile_file(write_config())
    checks = {name: [c.name for c in cs] for name, cs in build_checks(spec).items()}
    assert checks == {
        "title": ["required", "limits"],
        "category": ["required", "enum"],
        "color": [],
        "tags": ["limits"],
    }
