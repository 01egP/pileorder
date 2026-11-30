"""Images adapter: one image file = one unit."""

from __future__ import annotations

import hashlib
import io
import os
from collections.abc import Iterator
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from pileorder.errors import ConfigError, UnreadableInput
from pileorder.models import ImagePart, InputSpec, JobSpec, ScanEntry, SkippedEntry, Unit, UnitPayload

JPEG_QUALITY = 85


class ImagesAdapter:
    kind = "image"

    def scan(self, spec: InputSpec) -> Iterator[ScanEntry | SkippedEntry]:
        root = spec.path
        if not root.is_dir():
            raise ConfigError(f"input.path is not a folder: {root}")
        extensions = {f".{e}" for e in spec.extensions}
        limit_mb = round(spec.max_file_bytes / (1024 * 1024), 3)
        for path in _walk(root):
            if path.suffix.lower() not in extensions:
                continue
            unit_id = path.relative_to(root).as_posix()
            try:
                st = path.stat()
            except OSError as e:
                yield SkippedEntry(unit_id, path, self.kind, f"cannot read file: {e.strerror}")
                continue
            if st.st_size > spec.max_file_bytes:
                yield SkippedEntry(unit_id, path, self.kind, f"larger than {limit_mb:g} MB")
                continue
            if st.st_size == 0:
                yield SkippedEntry(unit_id, path, self.kind, "empty file")
                continue
            yield ScanEntry(unit_id, path, self.kind, st.st_size, st.st_mtime_ns)

    def fingerprint(self, entry: ScanEntry) -> str:
        try:
            data = entry.source.read_bytes()
        except OSError as e:
            raise UnreadableInput(f"cannot read file: {e.strerror}") from e
        try:
            with Image.open(io.BytesIO(data)) as img:
                img.verify()
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as e:
            raise UnreadableInput("not a readable image") from e
        return hashlib.sha256(data).hexdigest()

    def load(self, unit: Unit, spec: JobSpec) -> UnitPayload:
        parts = tuple(_encode(src, spec.model.image_max_side) for src in unit.sources)
        return UnitPayload(unit.id, parts)


def _walk(root: Path) -> Iterator[Path]:
    """Depth-first, sorted by name, hidden files and folders skipped — stable order across runs."""
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_dir(follow_symlinks=False):
            yield from _walk(Path(entry.path))
        elif entry.is_file():
            yield Path(entry.path)


def _encode(path: Path, max_side: int) -> ImagePart:
    """Resize to fit `max_side`, flatten transparency on white, re-encode as JPEG."""
    try:
        with Image.open(path) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail((max_side, max_side))
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
                background = Image.new("RGB", img.size, "white")
                background.paste(img, mask=img.getchannel("A"))
                img = background
            elif img.mode != "RGB":
                img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    except (UnidentifiedImageError, OSError) as e:
        raise UnreadableInput(f"cannot decode image: {e}") from e
    return ImagePart(buf.getvalue(), "image/jpeg")
