"""Images adapter: one image file = one unit, or several photos of one item grouped into a unit."""

from __future__ import annotations

import hashlib
import io
import os
from collections.abc import Iterator
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from pileorder.errors import ConfigError, UnreadableInput
from pileorder.models import (
    DroppedFile,
    GroupBy,
    ImagePart,
    InputSpec,
    JobSpec,
    ScanEntry,
    SkippedEntry,
    Unit,
    UnitPayload,
)

JPEG_QUALITY = 85


class ImagesAdapter:
    """One image file = one unit, or — with `group_by` — one unit per folder / per regex key.

    A group's members are ordered by path; `max_images_per_unit` keeps the first N. Members that are too
    large, empty or over the limit are left out of the unit and reported; a group with no member left is skipped.
    """

    kind = "image"

    def scan(self, spec: InputSpec) -> Iterator[ScanEntry | SkippedEntry]:
        root = spec.path
        if not root.is_dir():
            raise ConfigError(f"input.path is not a folder: {root}")
        files = _image_files(root, spec)
        if spec.group_by is GroupBy.NONE:
            for path in files:
                yield self._single(path, root, spec)
        elif spec.group_by is GroupBy.FOLDER:
            yield from self._by_folder(files, root, spec)
        else:
            yield from self._by_regex(files, root, spec)

    def fingerprint(self, entry: ScanEntry) -> str:
        """One file: its sha256. A group: sha256 of the members' sorted hashes (a one-photo group = that photo)."""
        hashes = [_file_hash(src, grouped=len(entry.sources) > 1) for src in entry.sources]
        if len(hashes) == 1:
            return hashes[0]
        return hashlib.sha256("\n".join(sorted(hashes)).encode("ascii")).hexdigest()

    def load(self, unit: Unit, spec: JobSpec) -> UnitPayload:
        parts = tuple(_encode(src, spec.model.image_max_side) for src in unit.sources)
        return UnitPayload(unit.id, parts)

    # --- scan helpers -----------------------------------------------------------------------------------

    def _single(self, path: Path, root: Path, spec: InputSpec) -> ScanEntry | SkippedEntry:
        unit_id = _rel(path, root)
        st, reason = _check_file(path, spec)
        if st is None:
            return SkippedEntry(unit_id, (path,), self.kind, reason)
        return ScanEntry(unit_id, (path,), self.kind, st.st_size, st.st_mtime_ns)

    def _by_folder(self, files: Iterator[Path], root: Path, spec: InputSpec) -> Iterator[ScanEntry | SkippedEntry]:
        """Files arrive folder by folder (`_image_files` lists a folder's files before its subfolders)."""
        folder: Path | None = None
        members: list[Path] = []
        for path in files:
            if path.parent == root:
                yield SkippedEntry(_rel(path, root), (path,), self.kind, "not in a subfolder (group_by: folder)")
                continue
            if path.parent != folder:
                if members:
                    yield self._group(_rel(folder, root), members, spec)  # type: ignore[arg-type]
                folder, members = path.parent, []
            members.append(path)
        if members:
            yield self._group(_rel(folder, root), members, spec)  # type: ignore[arg-type]

    def _by_regex(self, files: Iterator[Path], root: Path, spec: InputSpec) -> Iterator[ScanEntry | SkippedEntry]:
        """Groups can span folders, so the paths of matching files are held until the walk ends."""
        assert spec.group_regex is not None
        groups: dict[str, list[Path]] = {}
        for path in files:
            m = spec.group_regex.search(path.name)
            key = m.group("key") if m else None
            if not key:
                yield SkippedEntry(_rel(path, root), (path,), self.kind, "file name does not match group_regex")
                continue
            groups.setdefault(key, []).append(path)
        for key in sorted(groups):
            yield self._group(key, sorted(groups.pop(key), key=lambda p: _rel(p, root)), spec)

    def _group(self, unit_id: str, paths: list[Path], spec: InputSpec) -> ScanEntry | SkippedEntry:
        kept: list[tuple[Path, os.stat_result]] = []
        dropped: list[DroppedFile] = []
        limit = spec.max_images_per_unit
        for path in paths:
            st, reason = _check_file(path, spec)
            if st is None:
                dropped.append(DroppedFile(path, reason))
            elif limit is not None and len(kept) >= limit:
                dropped.append(DroppedFile(path, f"over max_images_per_unit ({limit})"))
            else:
                kept.append((path, st))
        if not kept:
            return SkippedEntry(unit_id, tuple(paths), self.kind, "no usable photo in the group")
        return ScanEntry(
            unit_id,
            tuple(p for p, _ in kept),
            self.kind,
            size=sum(st.st_size for _, st in kept),
            mtime_ns=_stamp(kept),
            dropped=tuple(dropped),
        )


def _image_files(root: Path, spec: InputSpec) -> Iterator[Path]:
    """Image files under `root`, a folder's own files (by name) before its subfolders (by name).

    Hidden files and folders are skipped. The order is stable across runs, and every folder's files come
    together — `group_by: folder` relies on that.
    """
    extensions = {f".{e}" for e in spec.extensions}
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return
    subfolders: list[Path] = []
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_dir(follow_symlinks=False):
            subfolders.append(Path(entry.path))
        elif entry.is_file() and Path(entry.name).suffix.lower() in extensions:
            yield Path(entry.path)
    for folder in subfolders:
        yield from _image_files(folder, spec)


def _check_file(path: Path, spec: InputSpec) -> tuple[os.stat_result, str] | tuple[None, str]:
    """The file's stat, or None and the reason it cannot be a unit (or a member of one)."""
    try:
        st = path.stat()
    except OSError as e:
        return None, f"cannot read file: {e.strerror}"
    if st.st_size > spec.max_file_bytes:
        return None, f"larger than {round(spec.max_file_bytes / (1024 * 1024), 3):g} MB"
    if st.st_size == 0:
        return None, "empty file"
    return st, ""


def _stamp(members: list[tuple[Path, os.stat_result]]) -> int:
    """A signed 64-bit stamp of every member's name, size and mtime — the group's scan-cache key."""
    digest = hashlib.blake2b(digest_size=8)
    for path, st in members:
        digest.update(f"{path}\0{st.st_size}\0{st.st_mtime_ns}\n".encode("utf-8", "surrogateescape"))
    return int.from_bytes(digest.digest(), "big", signed=True)


def _file_hash(path: Path, *, grouped: bool) -> str:
    """sha256 of a readable image. In a group the reason names the file, so the user can find it."""
    where = f"{path.name}: " if grouped else ""
    try:
        data = path.read_bytes()
    except OSError as e:
        raise UnreadableInput(f"{where}cannot read file: {e.strerror}") from e
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as e:
        raise UnreadableInput(f"{where}not a readable image") from e
    return hashlib.sha256(data).hexdigest()


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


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
