from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from pileorder.adapters.images import ImagesAdapter
from pileorder.errors import UnreadableInput
from pileorder.job import JobCompiler
from pileorder.models import ImagePart, ScanEntry, Unit

from .conftest import make_image


@pytest.fixture
def spec(write_config):
    return JobCompiler().compile_file(write_config())


def load(spec, path: Path) -> Image.Image:
    payload = ImagesAdapter().load(Unit("x", (path,), "image", "h"), spec)
    (part,) = payload.parts
    assert isinstance(part, ImagePart)
    assert part.mime == "image/jpeg"
    return Image.open(io.BytesIO(part.data))


def test_large_image_is_resized_to_max_side(spec, tmp_path):
    img = load(spec, make_image(tmp_path / "big.png", size=(2000, 1000)))
    assert img.size == (768, 384)
    assert img.format == "JPEG"


def test_small_image_is_not_upscaled(spec, tmp_path):
    assert load(spec, make_image(tmp_path / "small.jpg", size=(100, 50))).size == (100, 50)


def test_transparency_is_flattened_on_white(spec, tmp_path):
    img = load(spec, make_image(tmp_path / "t.png", color=(0, 0, 0, 0), mode="RGBA"))
    r, g, b = img.convert("RGB").getpixel((5, 5))
    assert min(r, g, b) > 240


def test_gif_and_palette_images_load(spec, tmp_path):
    assert load(spec, make_image(tmp_path / "a.gif", size=(20, 20))).mode == "RGB"


def test_fingerprint_is_content_based(tmp_path):
    a = make_image(tmp_path / "a.png", "red")
    b = make_image(tmp_path / "b.png", "red")
    c = make_image(tmp_path / "c.png", "blue")
    adapter = ImagesAdapter()

    def fp(p: Path) -> str:
        return adapter.fingerprint(ScanEntry(p.name, (p,), "image", p.stat().st_size, 0))

    assert fp(a) == fp(b) != fp(c)


def test_fingerprint_rejects_non_images(tmp_path):
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"\xff\xd8 not really")
    with pytest.raises(UnreadableInput, match="not a readable image"):
        ImagesAdapter().fingerprint(ScanEntry("bad.jpg", (bad,), "image", 10, 0))
