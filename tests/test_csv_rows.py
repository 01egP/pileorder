"""M2: spreadsheet rows as units — id column, text columns, image URLs (download, cache, failures)."""

from __future__ import annotations

import io
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

from pileorder.adapters import csv_rows
from pileorder.app import Pipeline
from pileorder.engine.prompt import build_system_prompt
from pileorder.errors import ConfigError, UnreadableInput
from pileorder.job.compiler import JobCompiler
from pileorder.models import ImagePart, TextPart
from pileorder.providers import FakeProvider

from .conftest import BASE_CONFIG
from .test_grouping import RecordingProvider

CSV_BLOCK = """  csv:
    id_column: sku
    text_columns: [name, description]
"""


def csv_config(block: str = CSV_BLOCK, extra_input: str = "") -> str:
    return BASE_CONFIG.replace(
        "  path: ./data\n", f"  adapter: csv\n  path: ./products.csv\n{extra_input}{block}"
    ).replace("Label each photo.", "Label each product.")


def write_csv(job_dir: Path, text: str, encoding: str = "utf-8", name: str = "products.csv") -> Path:
    path = job_dir / name
    path.write_bytes(text.encode(encoding))
    return path


PRODUCTS = (
    "sku,name,description,price\n"
    "A1,Red sneaker,Canvas shoe,40\n"
    "A2,Leather tote,,120\n"
    'A3,Wool hat,"Warm, knitted\nwith a pompom",25\n'
)


@pytest.fixture
def make_pipeline(write_config):
    opened: list[Pipeline] = []

    def _make(text: str | None = None) -> Pipeline:
        p = Pipeline.from_config(write_config(text or csv_config()))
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


# --- scan ---------------------------------------------------------------------------------------------------


def test_scan_one_unit_per_row(job_dir, make_pipeline):
    write_csv(job_dir, PRODUCTS)
    p = make_pipeline()
    report = p.scan()
    assert (report.total, report.new, report.skipped) == (3, 3, 0)
    assert _ids(p) == ["A1", "A2", "A3"]
    [unit] = p.store.units(["A1"])
    assert unit.kind == "row" and unit.sources == (job_dir / "products.csv",)


def test_rows_that_cannot_be_units_are_skipped_with_a_reason(job_dir, make_pipeline):
    write_csv(
        job_dir,
        "sku,name,description\n"
        "A1,Sneaker,\n"
        ",No id,\n"
        "A1,Second A1,\n"
        "\n"
        "A4,,\n"
        "A5, , \n",
    )
    p = make_pipeline()
    report = p.scan()
    assert report.total == 1
    assert report.skipped_reasons == {
        "empty id (column 'sku')": 1,
        "id repeats an earlier row (the first one is kept)": 1,
        "empty row: no text and no image URL": 2,
    }
    assert set(p.store.known_items()) == {"A1", "#row3", "A1#row4", "A4", "A5"}  # the blank line is not a row
    assert _load(p, "A1") == (TextPart("name: Sneaker"),)  # the first A1 is the one kept


def test_text_parts_leave_empty_cells_out_and_keep_multiline_cells(job_dir, make_pipeline):
    write_csv(job_dir, PRODUCTS)
    p = make_pipeline()
    p.scan()
    assert _load(p, "A1") == (TextPart("name: Red sneaker\ndescription: Canvas shoe"),)
    assert _load(p, "A2") == (TextPart("name: Leather tote"),)  # price is not a text column; description empty
    assert _load(p, "A3") == (TextPart("name: Wool hat\ndescription: Warm, knitted\nwith a pompom"),)


def test_bom_semicolons_and_another_encoding(job_dir, make_pipeline):
    write_csv(job_dir, "﻿sku;name;description\nБ1;Кроссовки;Красные\n", )
    p = make_pipeline(csv_config(CSV_BLOCK + "    delimiter: ';'\n"))
    p.scan()
    assert _load(p, "Б1") == (TextPart("name: Кроссовки\ndescription: Красные"),)

    write_csv(job_dir, "sku;name;description\nБ2;Шапка;Тёплая\n", encoding="cp1251", name="cp.csv")
    q = make_pipeline(
        csv_config(CSV_BLOCK + "    delimiter: ';'\n    encoding: cp1251\n").replace("products.csv", "cp.csv")
    )
    q.scan()
    assert _load(q, "Б2") == (TextPart("name: Шапка\ndescription: Тёплая"),)


def test_wrong_encoding_is_a_config_error_with_a_hint(job_dir, make_pipeline):
    write_csv(job_dir, "sku,name,description\nБ1,Шапка,\n", encoding="cp1251")
    p = make_pipeline()
    with pytest.raises(ConfigError, match=r"line 2: not valid utf-8 text — set input.csv.encoding"):
        p.scan()


def test_missing_column_names_the_header_and_hints_at_the_delimiter(job_dir, make_pipeline):
    write_csv(job_dir, "sku;name;description\nA1;Sneaker;\n")
    p = make_pipeline()
    with pytest.raises(ConfigError, match=r"no column 'sku', 'name', 'description'.*set csv.delimiter"):
        p.scan()
    write_csv(job_dir, "sku,title\nA1,Sneaker\n")
    with pytest.raises(ConfigError, match=r"no column 'name', 'description'; the header has 'sku', 'title'$"):
        p.scan()


def test_path_must_be_a_file(job_dir, make_pipeline):
    p = make_pipeline(csv_config().replace("./products.csv", "./data"))
    with pytest.raises(ConfigError, match="not a CSV file"):
        p.scan()


def test_rescan_finds_only_the_changed_row(job_dir, make_pipeline):
    write_csv(job_dir, PRODUCTS)
    p = make_pipeline()
    p.scan()
    p.run(provider=FakeProvider())
    # A2 edited, a column that is not sent edited (price), rows reordered, a row added.
    write_csv(
        job_dir,
        "sku,name,description,price\n"
        'A3,Wool hat,"Warm, knitted\nwith a pompom",30\n'
        "A2,Leather tote,Brown,120\n"
        "A1,Red sneaker,Canvas shoe,45\n"
        "A4,Belt,,10\n",
    )
    report = p.scan()
    assert (report.new, report.changed, report.unchanged) == (1, 1, 2)
    assert p.store.get_status("A1")[0] == "done" and p.store.get_status("A2")[0] == "pending"


def test_a_row_changed_after_scan_fails_instead_of_sending_other_content(job_dir, make_pipeline):
    path = write_csv(job_dir, PRODUCTS)
    p = make_pipeline()
    p.scan()
    path.write_text(PRODUCTS.replace("Canvas shoe", "Suede shoe"), encoding="utf-8")
    with pytest.raises(UnreadableInput, match="the row changed since scan"):
        _load(p, "A1")
    assert _load(p, "A2") == (TextPart("name: Leather tote"),)  # the index follows the file: other rows still load


def test_long_text_is_cut_with_a_note(job_dir, make_pipeline):
    write_csv(job_dir, "sku,name,description\nA1,Hat," + "x" * 500 + "\n")
    p = make_pipeline(csv_config(CSV_BLOCK + "    max_text_chars: 100\n"))
    p.scan()
    [part] = _load(p, "A1")
    assert part.text.startswith("name: Hat\ndescription: xxx")
    assert part.text.endswith("[Note: the text of this row was cut at 100 characters; 423 characters left out.]")


def test_equal_rows_are_processed_once(job_dir, make_pipeline):
    write_csv(job_dir, "sku,name,description\nA1,Hat,Wool\nA2,Hat,Wool\nA3,Belt,\n")
    p = make_pipeline()
    report = p.scan()
    assert report.duplicates == 1
    provider = FakeProvider()
    p.run(provider=provider)
    assert sum(len(c) for c in provider.calls) == 2
    assert p.store.get_status("A2")[0] == "done"


def test_run_and_export_by_row_id(job_dir, make_pipeline):
    write_csv(job_dir, PRODUCTS)
    p = make_pipeline()
    p.scan()
    provider = RecordingProvider()
    result = p.run(provider=provider)
    assert (result.done, result.failed) == (3, 0)
    assert provider.parts()["A2"] == (TextPart("name: Leather tote"),)
    [path] = p.export(["csv"])
    lines = path.read_text(encoding="utf-8").splitlines()
    assert [line.split(",")[0] for line in lines] == ["id", "A1", "A2", "A3"]


def test_prompt_explains_rows_and_images_only_when_there_is_an_image_column(job_dir, write_config):
    text_only = build_system_prompt(JobCompiler().compile_file(write_config(csv_config())))
    assert 'one spreadsheet row: lines "column: value"' in text_only
    assert "linked from the row" not in text_only
    with_image = csv_config(CSV_BLOCK + "    image_url_column: image\n")
    assert "linked from the row" in build_system_prompt(JobCompiler().compile_file(write_config(with_image)))


# --- config -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("block", "extra", "message"),
    [
        ("", "", "adapter: csv needs a `csv` block"),
        ("  csv:\n    id_column: sku\n", "", "name the columns sent to the model"),
        ("  csv:\n    id_column: sku\n    text_columns: [a, a]\n", "", "listed twice: a"),
        (CSV_BLOCK + "    encoding: utf-16\n", "", "encoding 'utf-16' is not supported"),
        (CSV_BLOCK + "    encoding: klingon\n", "", "unknown encoding 'klingon'"),
        (CSV_BLOCK + "    delimiter: ';;'\n", "", "at most 1 character"),
        (CSV_BLOCK, "  group_by: folder\n", "group_by: not for adapter: csv"),
        (CSV_BLOCK, "  path_hint: parents\n  extensions: [csv]\n", "extensions, path_hint: not for adapter: csv"),
    ],
)
def test_config_rules(write_config, block, extra, message):
    with pytest.raises(ConfigError, match=message):
        JobCompiler().compile_file(write_config(csv_config(block, extra)))


def test_csv_block_only_for_the_csv_adapter(write_config):
    text = BASE_CONFIG.replace("  path: ./data\n", "  path: ./data\n" + CSV_BLOCK)
    with pytest.raises(ConfigError, match="`csv` settings are only for adapter: csv"):
        JobCompiler().compile_file(write_config(text))


def test_cut_length_is_in_the_config_hash_columns_are_in_the_row_hash(write_config):
    def hash_of(block: str) -> str:
        return JobCompiler().compile_file(write_config(csv_config(block))).semantic_hash

    base = hash_of(CSV_BLOCK)
    assert hash_of(CSV_BLOCK + "    max_text_chars: 500\n") != base
    assert hash_of(CSV_BLOCK.replace("[name, description]", "[name]")) == base


# --- images by URL ------------------------------------------------------------------------------------------


def _jpeg(color: str = "red") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), color).save(buf, format="JPEG")
    return buf.getvalue()


class _Server:
    """A local HTTP server: path -> list of (status, body) answers, the last one repeated."""

    def __init__(self) -> None:
        self.routes: dict[str, list[tuple[int, bytes]]] = {}
        self.hits: dict[str, int] = {}
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                server.hits[self.path] = server.hits.get(self.path, 0) + 1
                answers = server.routes.get(self.path, [(404, b"")])
                status, body = answers.pop(0) if len(answers) > 1 else answers[0]
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the client stopped reading (an image over the size cap)

            def log_message(self, *args: object) -> None:
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server(monkeypatch) -> Iterator[_Server]:
    monkeypatch.setattr(csv_rows, "DOWNLOAD_BACKOFF_S", 0.0)
    s = _Server()
    yield s
    s.close()


IMAGE_BLOCK = """  csv:
    id_column: sku
    text_columns: [name]
    image_url_column: image
"""


def test_image_url_is_downloaded_once_and_sent_after_the_text(job_dir, make_pipeline, server):
    server.routes["/a.jpg"] = [(200, _jpeg())]
    write_csv(
        job_dir,
        f"sku,name,image\nA1,Sneaker,{server.base}/a.jpg\nA2,Sneaker copy,{server.base}/a.jpg\nA3,No photo,\n",
    )
    p = make_pipeline(csv_config(IMAGE_BLOCK))
    report = p.scan()
    assert report.notes == ("  rows with an image URL: 2 of 3 (downloaded at run time, cached)",)
    text, image = _load(p, "A1")
    assert text == TextPart("name: Sneaker") and isinstance(image, ImagePart) and image.mime == "image/jpeg"
    assert _load(p, "A3") == (TextPart("name: No photo"),)
    _load(p, "A2")
    _load(p, "A1")
    assert server.hits == {"/a.jpg": 1}  # one URL, fetched once: the cache serves the rest
    assert len(list((p.spec.state_dir / "downloads").iterdir())) == 1


def test_image_only_rows(job_dir, make_pipeline, server):
    server.routes["/a.jpg"] = [(200, _jpeg())]
    write_csv(job_dir, f"sku,image\nA1,{server.base}/a.jpg\n")
    block = "  csv:\n    id_column: sku\n    image_url_column: image\n"
    p = make_pipeline(csv_config(block))
    p.scan()
    [image] = _load(p, "A1")
    assert isinstance(image, ImagePart)


def test_not_a_link_is_skipped_at_scan(job_dir, make_pipeline):
    write_csv(job_dir, "sku,name,image\nA1,Sneaker,photos/a.jpg\n")
    p = make_pipeline(csv_config(IMAGE_BLOCK))
    assert p.scan().skipped_reasons == {"image URL is not an http(s) link": 1}


@pytest.mark.parametrize(
    ("answers", "reason", "hits"),
    [
        ([(404, b"")], "image URL: HTTP 404", 1),
        ([(503, b"")], "image URL: download failed after 3 attempts (HTTP 503)", 3),
        ([(200, b"<html>not found</html>")], "image URL: the response is not an image", 1),
        ([(200, b"x" * 2_000_000)], "image URL: larger than 1 MB", 1),
    ],
)
def test_image_failures_name_the_reason(job_dir, make_pipeline, server, answers, reason, hits):
    server.routes["/a.jpg"] = answers
    write_csv(job_dir, f"sku,name,image\nA1,Sneaker,{server.base}/a.jpg\n")
    p = make_pipeline(csv_config(IMAGE_BLOCK, extra_input="  max_file_mb: 1\n"))
    p.scan()
    with pytest.raises(UnreadableInput) as e:
        _load(p, "A1")
    assert e.value.reason == reason
    assert server.hits["/a.jpg"] == hits
    assert not (p.spec.state_dir / "downloads").exists()  # failures are not cached


def test_a_retried_download_succeeds(job_dir, make_pipeline, server):
    server.routes["/a.jpg"] = [(503, b""), (429, b""), (200, _jpeg())]
    write_csv(job_dir, f"sku,name,image\nA1,Sneaker,{server.base}/a.jpg\n")
    p = make_pipeline(csv_config(IMAGE_BLOCK))
    p.scan()
    assert isinstance(_load(p, "A1")[1], ImagePart)
    assert server.hits["/a.jpg"] == 3


def test_failed_download_fails_only_its_row_and_retry_failed_fetches_again(job_dir, make_pipeline, server):
    server.routes["/a.jpg"] = [(200, _jpeg())]
    server.routes["/b.jpg"] = [(404, b"")]
    write_csv(job_dir, f"sku,name,image\nA1,Sneaker,{server.base}/a.jpg\nA2,Tote,{server.base}/b.jpg\n")
    p = make_pipeline(csv_config(IMAGE_BLOCK))
    p.scan()
    result = p.run(provider=FakeProvider())
    assert (result.done, result.failed) == (1, 1)
    assert p.store.get_status("A2")[:2] == ("failed", "cannot load: image URL: HTTP 404")

    server.routes["/b.jpg"] = [(200, _jpeg("blue"))]
    result = p.run(retry_failed=True, provider=FakeProvider())
    assert (result.done, result.failed) == (1, 0)
    assert p.store.get_status("A2")[0] == "done"
