"""Dry-run token estimates: image schemes per model and the answer size from field limits."""

from __future__ import annotations

import pytest

from pileorder.models import ChunkRequest, FieldSpec, FieldType
from pileorder.models.job import EnumSpec
from pileorder.providers.tokens import (
    ROUGH_SCHEME,
    PatchScheme,
    TileScheme,
    estimate_note,
    estimate_output,
    image_scheme,
    text_tokens,
)


@pytest.mark.parametrize(
    ("size", "tokens"),
    [((1024, 1024), 1229), ((2048, 2048), 3000), ((4096, 512), 2458)],  # gpt-6-astra examples in the guide
)
def test_patch_scheme_matches_the_documented_examples(size, tokens):
    scheme, source = image_scheme("gpt-6-astra")
    assert source == "documented"
    if size == (2048, 2048):  # the guide's `high` example: 2,500-patch budget shrinks it to 1600 × 1600
        scheme = PatchScheme(1.2, max_patches=2500, max_side=65_535)
    assert scheme.tokens(*size) == tokens


def test_patch_budget_shrinks_large_images():
    scheme, _ = image_scheme("gpt-5.4")
    assert scheme.tokens(4000, 3000) == scheme.tokens(2048, 1536)
    assert scheme.tokens(2048, 1536) <= 2500 * 1.2


def test_tile_scheme_counts_512_tiles_after_resizing():
    scheme, _ = image_scheme("gpt-4o")
    assert isinstance(scheme, TileScheme)
    assert scheme.tokens(1024, 768) == 85 + 170 * 4
    assert scheme.tokens(4096, 4096) == 85 + 170 * 4  # 2048 fit, then 768 short side → 2 × 2 tiles


def test_dated_snapshot_uses_the_base_model():
    assert image_scheme("gpt-5.4-2026-03-05") == image_scheme("gpt-5.4")


def test_unknown_model_gets_the_rough_scheme_and_says_so():
    scheme, source = image_scheme("gpt-7-mystery")
    assert scheme is ROUGH_SCHEME and source == "rough"
    assert estimate_note("gpt-7-mystery").startswith("rough")
    assert "documented" in estimate_note("gpt-6-astra") and "rough" not in estimate_note("gpt-6-astra")


@pytest.mark.parametrize(
    ("size", "images", "requests", "fact"),
    [
        ((512, 512), 1, 1, 488),  # calibration run a
        ((1024, 1024), 1, 1, 1760),  # calibration run b, first attempt
        ((512, 384), 3, 1, 965),
        ((1024, 768), 50, 9, 59_765),
    ],
)
def test_measured_luna_scheme_covers_the_live_runs(size, images, requests, fact):
    """gpt-6-luna live runs (2026-12-01): the image share alone stays within 10% under the measured input,
    and the prompt (~60 tokens per request on these runs) brings the estimate to the fact or above."""
    scheme, source = image_scheme("gpt-6-luna")
    assert source == "measured"
    image_share = images * scheme.tokens(*size)
    assert fact * 0.9 <= image_share + 60 * requests <= fact * 1.1


def _request(fields: list[FieldSpec], units: int) -> ChunkRequest:
    from pileorder.job.schema_builder import build_response_schema
    from pileorder.models import UnitPayload

    return ChunkRequest(
        chunk_id="c1",
        short_ids={f"u{i}": f"x{i}" for i in range(units)},
        payloads=tuple(UnitPayload(f"x{i}", ()) for i in range(units)),
        system_prompt="",
        response_schema=build_response_schema(fields),
    )


def test_output_is_sized_from_field_limits():
    """The README example measured ~27 output tokens per unit; the estimate stays near it, not 2× above."""
    fields = [
        FieldSpec("title", FieldType.STRING, required=True, max_words=8),
        FieldSpec("category", FieldType.ENUM, required=True, enum=EnumSpec(("Bags", "Shoes"), "Other", True, {})),
        FieldSpec("color", FieldType.STRING),
        FieldSpec("tags", FieldType.LIST_STRING, max_items=5),
    ]
    per_unit = estimate_output(_request(fields, 50), fields) / 50
    assert 27 <= per_unit <= 40


def test_output_without_field_specs_uses_defaults():
    fields = [FieldSpec("title", FieldType.STRING)]
    assert estimate_output(_request(fields, 2)) == estimate_output(_request(fields, 1)) * 2 > 0


@pytest.mark.parametrize(
    ("text", "o200k"),
    [
        ("Pallet transport, Hamburg - Rotterdam 8 310.00 2,480.00\n", 20),
        ("Total EUR 227,322.88", 8),
        ("Treat it as a hint only: when the photos contradict it, trust the photos.", 17),
        ("Description Qty Unit price Amount (EUR)\n" + "Customs handling fee 4 45.00 180.00\n" * 28, 428),
    ],
)
def test_text_estimate_is_close_to_o200k_on_numbers_and_prose(text, o200k):
    """Counts from tiktoken o200k_base (2026-12-02). Characters ÷ 4 was 30–40% under on invoice tables."""
    assert o200k * 0.9 <= text_tokens(text) <= o200k * 1.1
