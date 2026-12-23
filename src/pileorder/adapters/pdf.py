"""PDF adapter: one document = one unit; documents over 10 pages are split into 10-page units.

A split unit's id carries its page range, `invoices/a.pdf#p11-20`: the range lives in the id, so
`Unit`, the manifest and the planner stay as they are. A document of up to 10 pages keeps the plain path as id.

What goes to the model, page by page (`pdf.mode`):
- `auto`: the page's text when it has a text layer (at least `min_text_chars` non-space characters),
  otherwise the page rendered as an image (a scan);
- `text`: text only, never images; `image`: every page as an image (layout matters: tables, forms).
Each page starts with a "Page N:" line (N is the page number in the document); text pages in a row go as one part.
Text above `max_text_chars` per unit is cut, with a note to the model.

PDFium is not thread-safe, and `load` runs in worker threads: every call into it holds one process-wide lock.
"""

from __future__ import annotations

import hashlib
import io
import re
import threading
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pypdfium2 as pdfium

from pileorder.adapters._files import check_file, input_files, rel_path
from pileorder.errors import ConfigError, UnreadableInput
from pileorder.models import (
    PDF_PAGES_PER_UNIT,
    ImagePart,
    InputSpec,
    JobSpec,
    Part,
    PdfMode,
    PdfSpec,
    ScanEntry,
    SkippedEntry,
    TextPart,
    Unit,
    UnitPayload,
)

JPEG_QUALITY = 85
MAX_RENDER_SCALE = 4.0  # never render above 288 dpi, whatever `image_max_side` asks for
_PAGES = re.compile(r"#p(?P<first>\d+)-(?P<last>\d+)$")
_NOTE_EXAMPLES = 3

# One lock for every PDFium call in the process: the library keeps global state and is not thread-safe.
_PDFIUM_LOCK = threading.Lock()


class PdfAdapter:
    kind = "pdf"

    def __init__(self) -> None:
        self._split: Counter[str] = Counter()  # document id -> units it was split into (last scan)

    def scan(self, spec: InputSpec) -> Iterator[ScanEntry | SkippedEntry]:
        root = spec.path
        if not root.is_dir():
            raise ConfigError(f"input.path is not a folder: {root}")
        self._split.clear()
        for path in input_files(root, spec):
            doc_id = rel_path(path, root)
            st, reason = check_file(path, spec)
            if st is None:
                yield SkippedEntry(doc_id, (path,), self.kind, reason)
                continue
            pages, reason = _page_count(path)
            if pages is None:
                yield SkippedEntry(doc_id, (path,), self.kind, reason)
                continue
            if pages <= PDF_PAGES_PER_UNIT:
                yield ScanEntry(doc_id, (path,), self.kind, st.st_size, st.st_mtime_ns)
                continue
            for first in range(1, pages + 1, PDF_PAGES_PER_UNIT):
                last = min(first + PDF_PAGES_PER_UNIT - 1, pages)
                yield ScanEntry(f"{doc_id}#p{first}-{last}", (path,), self.kind, st.st_size, st.st_mtime_ns)
                self._split[doc_id] += 1

    def scan_notes(self) -> list[str]:
        """Lines for the scan output: which documents were split into several units."""
        if not self._split:
            return []
        examples = ", ".join(f"{d} → {n}" for d, n in list(self._split.items())[:_NOTE_EXAMPLES])
        more = ", …" if len(self._split) > _NOTE_EXAMPLES else ""
        line = (
            f"  documents over {PDF_PAGES_PER_UNIT} pages, split into {PDF_PAGES_PER_UNIT}-page units: "
            f"{len(self._split)} → {sum(self._split.values())} units (e.g. {examples}{more})"
        )
        return [line]

    def fingerprint(self, entry: ScanEntry) -> str:
        """sha256 of the file; a part of a split document hashes the file's hash with its page range, so the
        parts of one document are never taken for duplicates of each other."""
        path = entry.sources[0]
        try:
            file_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as e:
            raise UnreadableInput(f"cannot read file: {e.strerror}") from e
        pages = page_range(entry.id)
        if pages is None:
            return file_hash
        return hashlib.sha256(f"{file_hash}#p{pages[0]}-{pages[1]}".encode("ascii")).hexdigest()

    def load(self, unit: Unit, spec: JobSpec) -> UnitPayload:
        pdf = spec.input.pdf or PdfSpec()
        path = unit.sources[0]
        with _PDFIUM_LOCK:
            doc = _open(path)
            try:
                first, last = page_range(unit.id) or (1, len(doc))
                if last > len(doc):
                    raise UnreadableInput(f"the document has {len(doc)} pages now, not {last}: scan again")
                parts = _pages(doc, first, last, pdf, spec.model.image_max_side)
            finally:
                doc.close()
        return UnitPayload(unit.id, parts)


def page_range(unit_id: str) -> tuple[int, int] | None:
    """`(first, last)` 1-based pages of a split unit (`a.pdf#p11-20`), or None for a whole document."""
    m = _PAGES.search(unit_id)
    return (int(m["first"]), int(m["last"])) if m else None


def _page_count(path: Path) -> tuple[int, str] | tuple[None, str]:
    with _PDFIUM_LOCK:
        try:
            doc = _open(path)
        except UnreadableInput as e:
            return None, e.reason
        try:
            pages = len(doc)
        finally:
            doc.close()
    if pages == 0:
        return None, "PDF has no pages"
    return pages, ""


def _open(path: Path) -> pdfium.PdfDocument:
    """Caller holds `_PDFIUM_LOCK`."""
    try:
        return pdfium.PdfDocument(path)
    except pdfium.PdfiumError as e:
        if "password" in str(e).lower():
            raise UnreadableInput("PDF is password-protected") from e
        raise UnreadableInput("not a readable PDF") from e
    except OSError as e:
        raise UnreadableInput(f"cannot read file: {e.strerror or e}") from e


def _pages(doc: pdfium.PdfDocument, first: int, last: int, pdf: PdfSpec, max_side: int) -> tuple[Part, ...]:
    """Caller holds `_PDFIUM_LOCK`.

    Pages in a row that go as text are joined into one text part ("Page 1:\n…\n\nPage 2:\n…"), and the
    "Page N:" line of an image page ends the text before it: the model reads one document text between images.
    (Token cost is the same as one part per page; measured on a live run, 2026-12-02.)
    """
    parts: list[Part] = []
    lines: list[str] = []  # text since the last image
    budget = pdf.max_text_chars
    cut = 0

    def flush() -> None:
        if lines:
            parts.append(TextPart("\n\n".join(lines)))
            lines.clear()

    for number in range(first, last + 1):
        page = doc[number - 1]
        try:
            text = "" if pdf.mode is PdfMode.IMAGE else _text(page)
            as_text = pdf.mode is PdfMode.TEXT or (
                pdf.mode is PdfMode.AUTO and _significant(text) >= pdf.min_text_chars
            )
            if not as_text:
                lines.append(f"Page {number}:")
                flush()
                parts.append(_render(page, max_side))
                continue
            text = text.strip() or "(no text on this page)"
            if len(text) > budget:
                cut += len(text) - budget
                text = text[:budget]
            budget -= len(text)
            lines.append(f"Page {number}:\n{text}" if text else f"Page {number}: (text left out, see the note below)")
        except pdfium.PdfiumError as e:
            raise UnreadableInput(f"page {number}: cannot read: {e}") from e
        finally:
            page.close()
    if cut:
        lines.append(
            f"[Note: the text of this unit was cut at {pdf.max_text_chars} characters; {cut} characters left out.]"
        )
    flush()
    return tuple(parts)


def _text(page: pdfium.PdfPage) -> str:
    textpage = page.get_textpage()
    try:
        return textpage.get_text_bounded().replace("\r\n", "\n")
    finally:
        textpage.close()


def _significant(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _render(page: pdfium.PdfPage, max_side: int) -> ImagePart:
    """Fit the page into `max_side` pixels (points are 1/72 inch), white background, JPEG."""
    width, height = page.get_size()
    scale = min(MAX_RENDER_SCALE, max_side / max(width, height, 1.0))
    # pypdfium2 documents `scale` as a float, but its default makes the type look like int.
    bitmap = page.render(scale=scale)  # pyright: ignore[reportArgumentType]
    try:
        img = bitmap.to_pil()
        if img.mode != "RGB":
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    finally:
        bitmap.close()
    return ImagePart(buf.getvalue(), "image/jpeg")
