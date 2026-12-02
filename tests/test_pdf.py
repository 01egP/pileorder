"""M2: PDF documents — text layer or page images, 10-page split, page-range hashes, config rules."""

from __future__ import annotations

import io
import shutil
from concurrent.futures import ThreadPoolExecutor

import pypdfium2 as pdfium
import pytest
from PIL import Image

from pileorder.adapters import pdf as pdf_adapter
from pileorder.adapters.pdf import page_range
from pileorder.app import Pipeline
from pileorder.engine.prompt import build_system_prompt
from pileorder.errors import ConfigError, UnreadableInput
from pileorder.job.compiler import JobCompiler
from pileorder.models import ImagePart, TextPart

from .conftest import BASE_CONFIG
from .pdfs import merged_pdf_bytes, scan_pdf_bytes, text_pages, text_pdf_bytes, write
from .test_grouping import RecordingProvider

PDF_CONFIG = BASE_CONFIG.replace("  path: ./data\n", "  adapter: pdf\n  path: ./data\n").replace(
    "Label each photo.", "Read each document."
)


def pdf_config(pdf: str = "", batching: str = "") -> str:
    text = PDF_CONFIG
    if pdf:
        text = text.replace("  path: ./data\n", f"  path: ./data\n  pdf:\n{pdf}")
    if batching:
        text += f"batching:\n{batching}"
    return text


@pytest.fixture
def make_pipeline(write_config):
    opened: list[Pipeline] = []

    def _make(text: str = PDF_CONFIG) -> Pipeline:
        p = Pipeline.from_config(write_config(text))
        opened.append(p)
        return p

    yield _make
    for p in opened:
        p.close()


def _load(p: Pipeline, unit_id: str):
    [unit] = p.store.units([unit_id])
    return p.adapter.load(unit, p.spec).parts


def _ids(p: Pipeline) -> list[str]:
    return sorted(p.store.known_items())


# --- scan: units, split, skipped ------------------------------------------------------------------------------


def test_a_document_up_to_ten_pages_is_one_unit_with_the_plain_path(make_pipeline, job_dir):
    write(job_dir / "data" / "a.pdf", text_pdf_bytes(text_pages(3)))
    write(job_dir / "data" / "ten.pdf", text_pdf_bytes(text_pages(10)))
    p = make_pipeline()
    report = p.scan()
    assert (report.total, report.skipped) == (2, 0)
    assert _ids(p) == ["a.pdf", "ten.pdf"]
    assert "split" not in report.summary()


def test_a_long_document_is_split_into_ten_page_units_and_the_scan_says_so(make_pipeline, job_dir):
    write(job_dir / "data" / "long" / "report.pdf", text_pdf_bytes(text_pages(23)))
    p = make_pipeline()
    report = p.scan()
    assert _ids(p) == ["long/report.pdf#p1-10", "long/report.pdf#p11-20", "long/report.pdf#p21-23"]
    summary = report.summary()
    assert "split into 10-page units: 1 → 3 units" in summary
    assert "long/report.pdf → 3" in summary


def test_unreadable_empty_and_password_protected_files_are_skipped_with_a_reason(make_pipeline, job_dir, monkeypatch):
    write(job_dir / "data" / "bad.pdf", b"not a pdf at all")
    write(job_dir / "data" / "empty.pdf", b"")
    write(job_dir / "data" / "locked.pdf", text_pdf_bytes(text_pages(1)))
    write(job_dir / "data" / "ok.pdf", text_pdf_bytes(text_pages(1)))
    real = pdfium.PdfDocument

    def fake_open(src, *args, **kwargs):
        if str(src).endswith("locked.pdf"):
            raise pdfium.PdfiumError("Failed to load document (PDFium: Incorrect password error).")
        return real(src, *args, **kwargs)

    monkeypatch.setattr(pdf_adapter.pdfium, "PdfDocument", fake_open)
    report = make_pipeline().scan()
    assert report.total == 1
    assert report.skipped_reasons == {
        "not a readable PDF": 1,
        "empty file": 1,
        "PDF is password-protected": 1,
    }


def test_only_pdf_files_are_picked_up_by_default(make_pipeline, job_dir):
    write(job_dir / "data" / "a.pdf", text_pdf_bytes(text_pages(1)))
    write(job_dir / "data" / "b.PDF", text_pdf_bytes(text_pages(1)))
    (job_dir / "data" / "photo.jpg").write_bytes(b"x")
    p = make_pipeline()
    p.scan()
    assert _ids(p) == ["a.pdf", "b.PDF"]


def test_page_range_is_read_only_from_a_trailing_suffix():
    assert page_range("a.pdf#p11-20") == (11, 20)
    assert page_range("dir/a.pdf") is None
    assert page_range("x#p1-2/a.pdf") is None


# --- hashes: parts are not duplicates of each other ------------------------------------------------------------


def test_parts_of_one_document_get_different_hashes_and_are_never_duplicates(make_pipeline, job_dir):
    write(job_dir / "data" / "a.pdf", text_pdf_bytes(text_pages(23)))
    p = make_pipeline()
    report = p.scan()
    assert report.duplicates == 0
    hashes = {item.content_hash for item in p.store.known_items().values()}
    assert len(hashes) == 3


def test_copies_of_a_document_are_duplicates_part_by_part(make_pipeline, job_dir):
    data = job_dir / "data"
    write(data / "a.pdf", text_pdf_bytes(text_pages(23)))
    shutil.copy(data / "a.pdf", data / "copy.pdf")
    write(data / "short.pdf", text_pdf_bytes(text_pages(2)))
    shutil.copy(data / "short.pdf", data / "short-copy.pdf")
    report = make_pipeline().scan()
    assert report.duplicates == 4  # three parts of the long copy + the short copy


def test_rescan_of_an_unchanged_document_keeps_its_parts(make_pipeline, job_dir):
    write(job_dir / "data" / "a.pdf", text_pdf_bytes(text_pages(12)))
    p = make_pipeline()
    p.scan()
    report = p.scan()
    assert (report.unchanged, report.new, report.changed) == (2, 0, 0)


# --- load: what the model gets --------------------------------------------------------------------------------


def test_auto_sends_text_pages_as_text_and_scanned_pages_as_images(make_pipeline, job_dir):
    doc = merged_pdf_bytes(text_pdf_bytes(text_pages(1)), scan_pdf_bytes(1))
    write(job_dir / "data" / "mixed.pdf", doc)
    p = make_pipeline()
    p.scan()
    parts = _load(p, "mixed.pdf")
    assert len(parts) == 2
    assert isinstance(parts[0], TextPart) and parts[0].text.startswith("Page 1:\nInvoice page 1")
    assert "Example Supplies" in parts[0].text
    assert parts[0].text.endswith("\n\nPage 2:")  # the image page's line closes the text before it
    assert isinstance(parts[1], ImagePart) and parts[1].mime == "image/jpeg"


def test_a_page_with_little_text_counts_as_a_scan(make_pipeline, job_dir):
    write(job_dir / "data" / "a.pdf", text_pdf_bytes([["p. 2"]]))  # a page number only
    p = make_pipeline()
    p.scan()
    parts = _load(p, "a.pdf")
    assert [type(x) for x in parts] == [TextPart, ImagePart]
    p2 = make_pipeline(pdf_config(pdf="    min_text_chars: 3\n"))
    p2.scan()
    assert [type(x) for x in _load(p2, "a.pdf")] == [TextPart]


def test_page_images_fit_image_max_side(make_pipeline, job_dir):
    write(job_dir / "data" / "s.pdf", scan_pdf_bytes(1))
    p = make_pipeline(PDF_CONFIG.replace("  name: test-model\n", "  name: test-model\n  image_max_side: 400\n"))
    p.scan()
    image = _load(p, "s.pdf")[1]
    with Image.open(io.BytesIO(image.data)) as img:
        assert max(img.size) == 400


def test_text_mode_never_sends_images_and_image_mode_always_does(make_pipeline, job_dir):
    write(job_dir / "data" / "mixed.pdf", merged_pdf_bytes(text_pdf_bytes(text_pages(1)), scan_pdf_bytes(1)))
    text = make_pipeline(pdf_config(pdf="    mode: text\n"))
    text.scan()
    parts = _load(text, "mixed.pdf")
    assert len(parts) == 1 and isinstance(parts[0], TextPart)
    assert parts[0].text.endswith("\n\nPage 2:\n(no text on this page)")

    image = make_pipeline(pdf_config(pdf="    mode: image\n"))
    image.scan()
    parts = _load(image, "mixed.pdf")
    assert [type(x) for x in parts] == [TextPart, ImagePart, TextPart, ImagePart]


def test_a_part_of_a_split_document_sends_its_own_pages_numbered_as_in_the_document(make_pipeline, job_dir):
    write(job_dir / "data" / "a.pdf", text_pdf_bytes(text_pages(23)))
    p = make_pipeline()
    p.scan()
    [part] = _load(p, "a.pdf#p21-23")  # text pages in a row: one part
    pages = part.text.split("\n\n")
    assert [x.split("\n")[0] for x in pages] == ["Page 21:", "Page 22:", "Page 23:"]
    assert "Invoice page 22" in pages[1]


def test_text_over_the_limit_is_cut_with_a_note(make_pipeline, job_dir):
    long_page = ["x" * 90] * 40  # ~3 600 characters a page
    write(job_dir / "data" / "a.pdf", text_pdf_bytes([long_page] * 3))
    p = make_pipeline(pdf_config(pdf="    max_text_chars: 5000\n"))
    p.scan()
    [part] = _load(p, "a.pdf")
    pages = part.text.split("\n\n")
    assert sum(len(t.split("\n", 1)[1]) for t in pages[:2]) == 5000
    assert pages[2].startswith("Page 3: (text left out")
    assert pages[-1].startswith("[Note: the text of this unit was cut at 5000 characters")


def test_a_document_that_lost_pages_since_scan_fails_with_a_hint(make_pipeline, job_dir):
    path = write(job_dir / "data" / "a.pdf", text_pdf_bytes(text_pages(23)))
    p = make_pipeline()
    p.scan()
    path.write_bytes(text_pdf_bytes(text_pages(12)))
    with pytest.raises(UnreadableInput, match="scan again"):
        _load(p, "a.pdf#p21-23")


def test_loads_from_many_threads_at_once_do_not_crash(make_pipeline, job_dir):
    for i in range(6):
        write(job_dir / "data" / f"{i}.pdf", merged_pdf_bytes(text_pdf_bytes(text_pages(2)), scan_pdf_bytes(2)))
    p = make_pipeline()
    p.scan()
    units = p.store.units(_ids(p))
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda u: p.adapter.load(u, p.spec), units * 4))
    assert all(len(r.parts) == 4 for r in results)  # text (pages 1–2, "Page 3:"), image, "Page 4:", image


# --- end to end on the fake provider --------------------------------------------------------------------------


def test_run_on_pdfs_with_the_fake_provider(make_pipeline, job_dir):
    data = job_dir / "data"
    write(data / "typed.pdf", text_pdf_bytes(text_pages(2)))
    write(data / "scanned.pdf", scan_pdf_bytes(2))
    write(data / "long.pdf", text_pdf_bytes(text_pages(12)))
    p = make_pipeline()
    p.scan()
    provider = RecordingProvider()
    result = p.run(provider=provider)
    assert (result.done, result.failed) == (4, 0)
    parts = provider.parts()
    assert any(isinstance(x, ImagePart) for x in parts["scanned.pdf"])
    assert parts["long.pdf#p11-12"][0].text.startswith("Page 11:")
    assert "Page N:" in build_system_prompt(p.spec)


def test_the_pdf_rule_and_document_wording_only_in_pdf_jobs(make_pipeline):
    pdf_prompt = build_system_prompt(
        make_pipeline(pdf_config().replace("  path: ./data\n", "  path: ./data\n  path_hint: parents\n")).spec
    )
    image_prompt = build_system_prompt(
        make_pipeline(BASE_CONFIG.replace("  path: ./data\n", "  path: ./data\n  path_hint: parents\n")).spec
    )
    assert "Page N:" in pdf_prompt and "trust the document" in pdf_prompt
    assert "Page N:" not in image_prompt and "trust the photos" in image_prompt


# --- config ----------------------------------------------------------------------------------------------------


def compile_text(write_config, text):
    return JobCompiler().compile_file(write_config(text))


def test_pdf_settings_and_defaults(write_config):
    spec = compile_text(write_config, PDF_CONFIG)
    assert spec.input.extensions == ("pdf",)
    assert spec.input.pdf is not None and spec.input.pdf.mode.value == "auto"
    assert compile_text(write_config, BASE_CONFIG).input.pdf is None


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (PDF_CONFIG.replace("  path: ./data\n", "  path: ./data\n  group_by: folder\n"), "already one unit"),
        (BASE_CONFIG.replace("  path: ./data\n", "  path: ./data\n  pdf:\n    mode: text\n"), "only for adapter: pdf"),
        (pdf_config(pdf="    mode: ocr\n"), "mode"),
    ],
)
def test_invalid_pdf_settings(write_config, text, message):
    with pytest.raises(ConfigError, match=message):
        compile_text(write_config, text)


@pytest.mark.parametrize(
    ("pdf", "batching", "chunk_size"),
    [
        ("", "", 1),  # up to 10 page images a unit, cap 12: one document a request
        ("", "  max_images_per_request: 30\n", 3),
        ("    mode: text\n", "", 6),  # no images: chunk_size as set
        ("    mode: image\n", "  chunk_size: 2\n  max_images_per_request: 100\n", 2),
    ],
)
def test_chunk_size_keeps_page_images_under_the_request_cap(write_config, pdf, batching, chunk_size):
    assert compile_text(write_config, pdf_config(pdf=pdf, batching=batching)).batching.chunk_size == chunk_size


def test_pdf_settings_change_the_hash(write_config):
    base = compile_text(write_config, PDF_CONFIG).semantic_hash
    assert compile_text(write_config, pdf_config(pdf="    mode: image\n")).semantic_hash != base
    assert compile_text(write_config, pdf_config(pdf="    max_text_chars: 9000\n")).semantic_hash != base
