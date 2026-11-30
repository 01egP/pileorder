from __future__ import annotations

import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image

BASE_CONFIG = """
job: test-job
input:
  path: ./data
model:
  provider: openai
  name: test-model
instructions: Label each photo.
fields:
  - name: title
    type: string
    required: true
    max_words: 6
  - name: category
    type: enum
    required: true
    values_file: ./categories.txt
  - name: color
    type: string
  - name: tags
    type: list[string]
    max_items: 5
"""


def make_image(path: Path, color: str = "red", size: tuple[int, int] = (32, 24), mode: str = "RGB") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fmt = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP", ".gif": "GIF"}[path.suffix.lower()]
    Image.new(mode, size, color).save(path, format=fmt)
    return path


@pytest.fixture
def job_dir(tmp_path: Path) -> Path:
    (tmp_path / "data").mkdir()
    (tmp_path / "categories.txt").write_text("# store categories\nShoes\nBags\n\nHats\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def write_config(job_dir: Path) -> Callable[..., Path]:
    def _write(text: str = BASE_CONFIG, name: str = "job.yaml") -> Path:
        path = job_dir / name
        path.write_text(textwrap.dedent(text), encoding="utf-8")
        return path

    return _write
