"""CSV adapter: one spreadsheet row = one unit; `input.path` is the CSV file.

The unit id is the row's value in `csv.id_column` — the key that joins the results back to the client's sheet.
What goes to the model: the `text_columns` as "column: value" lines (empty cells left out), then the image from
`image_url_column` when the row has one.

Scan reads the file once, streaming. Each row's content hash (the columns sent, with their names) is taken on
the way and travels on the entry (`RowEntry`); `size` / `mtime_ns` are the row's length and a stamp of that hash,
so the scanner's cache sees exactly the rows that changed — not the whole file each time it is saved.

Load finds a row by its byte offset: an index id -> offset is built once per process on the first load (one more
pass over the file) and rebuilt when the file changes. A row whose content no longer matches its hash fails with
"scan again" instead of sending something else under its id.

Images are downloaded at load, never at scan (scan stays offline and fast), with a timeout, a size cap
(`input.max_file_mb`) and retries on network errors and HTTP 429 / 5xx, into `<state_dir>/downloads/`, keyed by
the URL's hash: a URL is fetched once per job. A row whose image cannot be fetched fails with the reason in the
manifest; `run --retry-failed` tries it again.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from PIL import Image, UnidentifiedImageError

from pileorder import __version__
from pileorder.adapters.images import encode_image
from pileorder.errors import ConfigError, UnreadableInput
from pileorder.models import (
    CsvSpec,
    InputSpec,
    JobSpec,
    Part,
    ScanEntry,
    SkippedEntry,
    TextPart,
    Unit,
    UnitPayload,
)

FIELD_SIZE_LIMIT = 16 * 1024 * 1024  # the csv module's default (128 KB per cell) is too small for long texts
DOWNLOAD_TIMEOUT_S = 30.0
DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_BACKOFF_S = 1.0  # 1 s, then 2 s
DOWNLOADS_DIR = "downloads"
_RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}
_URL_SCHEMES = ("http://", "https://")

csv.field_size_limit(max(csv.field_size_limit(), FIELD_SIZE_LIMIT))


@dataclass(frozen=True)
class RowEntry(ScanEntry):
    """A row found by scan, with its content hash already taken (the row is not read a second time)."""

    row_hash: str = ""


@dataclass(frozen=True)
class _Row:
    text: tuple[tuple[str, str], ...]  # (column, value) of the non-empty text cells, in config order
    image_url: str | None

    @property
    def material(self) -> str:
        return json.dumps({"text": [list(t) for t in self.text], "image_url": self.image_url}, ensure_ascii=False)

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.material.encode("utf-8")).hexdigest()


class CsvRowsAdapter:
    kind = "row"

    def __init__(self) -> None:
        self._index: _RowIndex | None = None
        self._index_lock = threading.Lock()
        self._rows = 0
        self._with_image = 0

    # --- scan -------------------------------------------------------------------------------------------

    def scan(self, spec: InputSpec) -> Iterator[ScanEntry | SkippedEntry]:
        c = _csv_spec(spec)
        path = spec.path
        if not path.is_file():
            raise ConfigError(f"input.path is not a CSV file: {path}")
        self._rows = self._with_image = 0
        seen: dict[str, int] = {}  # id -> line of its first row
        sources = (path,)
        with _open(path) as fh:
            records = _records(fh, c, path)
            columns = _columns(next(records, None), c, path)
            for _offset, line, cells in records:
                if not any(cell.strip() for cell in cells):
                    continue  # a blank line is not a row
                unit_id = _cell(cells, columns.id).strip()
                if not unit_id:
                    yield SkippedEntry(f"#row{line}", sources, self.kind, f"empty id (column '{c.id_column}')")
                    continue
                if unit_id in seen:
                    yield SkippedEntry(
                        f"{unit_id}#row{line}", sources, self.kind, "id repeats an earlier row (the first one is kept)"
                    )
                    continue
                seen[unit_id] = line
                row = columns.row(cells)
                if not row.text and row.image_url is None:
                    yield SkippedEntry(unit_id, sources, self.kind, "empty row: no text and no image URL")
                    continue
                if row.image_url is not None and not row.image_url.lower().startswith(_URL_SCHEMES):
                    yield SkippedEntry(unit_id, sources, self.kind, "image URL is not an http(s) link")
                    continue
                self._rows += 1
                self._with_image += row.image_url is not None
                material = row.material.encode("utf-8")
                digest = hashlib.sha256(material).hexdigest()
                yield RowEntry(
                    unit_id,
                    sources,
                    self.kind,
                    size=len(material),
                    mtime_ns=int.from_bytes(bytes.fromhex(digest[:16]), "big", signed=True),
                    row_hash=digest,
                )

    def scan_notes(self) -> list[str]:
        if not self._with_image:
            return []
        return [f"  rows with an image URL: {self._with_image} of {self._rows} (downloaded at run time, cached)"]

    def fingerprint(self, entry: ScanEntry) -> str:
        if not isinstance(entry, RowEntry) or not entry.row_hash:
            raise UnreadableInput("row was not read by scan")  # never happens: scan builds every entry
        return entry.row_hash

    # --- load -------------------------------------------------------------------------------------------

    def load(self, unit: Unit, spec: JobSpec) -> UnitPayload:
        c = _csv_spec(spec.input)
        row = self._index_for(spec.input.path, c).read(unit.id)
        if row.content_hash != unit.content_hash:
            raise UnreadableInput("the row changed since scan: run `pileorder scan` again")
        parts: list[Part] = []
        if row.text:
            parts.append(TextPart(_text(row, c.max_text_chars)))
        if row.image_url is not None:
            cache = spec.state_dir / DOWNLOADS_DIR
            image = fetch_image(row.image_url, cache, spec.input.max_file_bytes)
            parts.append(encode_image(image, spec.model.image_max_side))
        return UnitPayload(unit.id, tuple(parts))

    def _index_for(self, path: Path, c: CsvSpec) -> _RowIndex:
        """The row index, built on first use and again when the file changes (load runs in many threads)."""
        try:
            st = path.stat()
        except OSError as e:
            raise UnreadableInput(f"cannot read the CSV file: {e.strerror}") from e
        with self._index_lock:
            index = self._index
            if index is None or (index.size, index.mtime_ns) != (st.st_size, st.st_mtime_ns):
                index = self._index = _RowIndex.build(path, c, st)
            return index


# --- reading the file ---------------------------------------------------------------------------------------


class _Lines:
    """Binary lines decoded one at a time, with the byte offset of the next unread line.

    `csv.reader` pulls exactly the lines a record needs, so the offset before each `next()` is where the record
    starts — even when a quoted cell spans several lines.
    """

    def __init__(self, fh: IO[bytes], encoding: str, path: Path, line: int = 0) -> None:
        self.fh = fh
        self.name = encoding
        # utf-8 files from Excel start with a BOM; utf-8-sig drops it (and reads files without one the same way).
        self.encoding = "utf-8-sig" if encoding.replace("_", "-").lower() in ("utf-8", "utf8") else encoding
        self.path = path
        self.offset = fh.tell()
        self.line = line  # physical lines read so far

    def __iter__(self) -> _Lines:
        return self

    def __next__(self) -> str:
        raw = self.fh.readline()
        if not raw:
            raise StopIteration
        self.offset += len(raw)
        self.line += 1
        try:
            return raw.decode(self.encoding)
        except UnicodeDecodeError:
            raise ConfigError(
                f"{self.path.name}, line {self.line}: not valid {self.name} text — set input.csv.encoding "
                "(e.g. cp1251, latin-1)"
            ) from None


def _open(path: Path) -> IO[bytes]:
    try:
        return path.open("rb")
    except OSError as e:
        raise ConfigError(f"cannot read the CSV file {path}: {e.strerror}") from e


def _records(fh: IO[bytes], c: CsvSpec, path: Path) -> Iterator[tuple[int, int, list[str]]]:
    """(byte offset, first line number, cells) of every record, the header included."""
    lines = _Lines(fh, c.encoding, path)
    reader = csv.reader(lines, delimiter=c.delimiter)
    while True:
        offset, line = lines.offset, lines.line + 1
        try:
            cells = next(reader)
        except StopIteration:
            return
        except csv.Error as e:
            raise ConfigError(f"{path.name}, line {line}: not a valid CSV row: {e}") from None
        yield offset, line, cells


@dataclass(frozen=True)
class _Columns:
    id: int
    text: tuple[tuple[str, int], ...]
    image: int | None

    def row(self, cells: list[str]) -> _Row:
        text = tuple((name, v) for name, i in self.text if (v := _cell(cells, i).strip()))
        url = _cell(cells, self.image).strip() if self.image is not None else ""
        return _Row(text, url or None)


def _columns(header: tuple[int, int, list[str]] | None, c: CsvSpec, path: Path) -> _Columns:
    if header is None:
        raise ConfigError(f"{path.name} is empty: the first line must name the columns")
    names = [h.strip() for h in header[2]]
    position: dict[str, int] = {}
    for i, name in enumerate(names):
        if name and name in position:
            raise ConfigError(f"{path.name}: column '{name}' appears twice in the header")
        position.setdefault(name, i)
    wanted = [c.id_column, *c.text_columns, *([c.image_url_column] if c.image_url_column else [])]
    missing = [w for w in wanted if w not in position]
    if missing:
        listed = ", ".join(f"'{n}'" for n in names if n)
        hint = "" if c.delimiter != "," or len(names) > 1 else " (is the file separated by ';'? set csv.delimiter)"
        absent = ", ".join(repr(m) for m in missing)
        raise ConfigError(f"{path.name}: no column {absent}; the header has {listed}{hint}")
    return _Columns(
        id=position[c.id_column],
        text=tuple((name, position[name]) for name in c.text_columns),
        image=position[c.image_url_column] if c.image_url_column else None,
    )


def _cell(cells: list[str], i: int | None) -> str:
    return cells[i] if i is not None and i < len(cells) else ""


@dataclass(frozen=True)
class _RowIndex:
    path: Path
    size: int
    mtime_ns: int
    columns: _Columns
    spec: CsvSpec
    offsets: dict[str, int]  # id -> byte offset of its first row

    @classmethod
    def build(cls, path: Path, c: CsvSpec, st: os.stat_result) -> _RowIndex:
        offsets: dict[str, int] = {}
        try:
            with _open(path) as fh:
                records = _records(fh, c, path)
                columns = _columns(next(records, None), c, path)
                for offset, _line, cells in records:
                    unit_id = _cell(cells, columns.id).strip()
                    if unit_id and unit_id not in offsets:
                        offsets[unit_id] = offset
        except ConfigError as e:
            raise UnreadableInput(f"the CSV file cannot be read now ({e}): run `pileorder scan` again") from e
        return cls(path, st.st_size, st.st_mtime_ns, columns, c, offsets)

    def read(self, unit_id: str) -> _Row:
        offset = self.offsets.get(unit_id)
        if offset is None:
            raise UnreadableInput("the row is gone from the CSV file: run `pileorder scan` again")
        try:
            with _open(self.path) as fh:
                fh.seek(offset)
                record = next(_records(fh, self.spec, self.path), None)
        except (ConfigError, OSError) as e:
            raise UnreadableInput(f"cannot read the row: {e}") from e
        if record is None:
            raise UnreadableInput("the row is gone from the CSV file: run `pileorder scan` again")
        return self.columns.row(record[2])


def _csv_spec(spec: InputSpec) -> CsvSpec:
    if spec.csv is None:
        raise ConfigError("adapter: csv needs a `csv` block in input")
    return spec.csv


def _text(row: _Row, max_chars: int) -> str:
    text = "\n".join(f"{name}: {value}" for name, value in row.text)
    if len(text) <= max_chars:
        return text
    cut = len(text) - max_chars
    note = f"[Note: the text of this row was cut at {max_chars} characters; {cut} characters left out.]"
    return f"{text[:max_chars]}\n{note}"


# --- images by URL ----------------------------------------------------------------------------------------


def fetch_image(url: str, cache_dir: Path, max_bytes: int) -> Path:
    """The image at `url` as a file in `cache_dir` — downloaded on the first call, read from disk after that.

    Raises `UnreadableInput` with a short reason (HTTP status, timeout, too large, not an image).
    """
    target = cache_dir / hashlib.sha256(url.encode("utf-8")).hexdigest()
    if target.is_file():
        return target
    data = _download(url, max_bytes)
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as e:
        raise UnreadableInput("image URL: the response is not an image") from e
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)  # atomic: two rows with one URL never see half a file
    finally:
        tmp.unlink(missing_ok=True)
    return target


def _download(url: str, max_bytes: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": f"pileorder/{__version__}", "Accept": "image/*"})
    last = ""
    for attempt in range(DOWNLOAD_ATTEMPTS):
        if attempt:
            time.sleep(DOWNLOAD_BACKOFF_S * 2 ** (attempt - 1))
        try:
            with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_S) as resp:
                length = resp.headers.get("Content-Length")
                if length is not None and length.isdigit() and int(length) > max_bytes:
                    raise UnreadableInput(f"image URL: larger than {_mb(max_bytes)} MB")
                data = resp.read(max_bytes + 1)
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in _RETRY_STATUS:
                continue
            raise UnreadableInput(f"image URL: {last}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            reason = getattr(e, "reason", e)
            last = "timed out" if isinstance(reason, TimeoutError) or "timed out" in str(reason) else str(reason)
            continue
        if len(data) > max_bytes:
            raise UnreadableInput(f"image URL: larger than {_mb(max_bytes)} MB")
        if not data:
            raise UnreadableInput("image URL: empty response")
        return data
    raise UnreadableInput(f"image URL: download failed after {DOWNLOAD_ATTEMPTS} attempts ({last})")


def _mb(n: int) -> str:
    return f"{round(n / (1024 * 1024), 3):g}"
