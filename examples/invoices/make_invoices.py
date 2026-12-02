"""Make the synthetic invoice set for the PDF demo: `uv run python examples/invoices/make_invoices.py`.

Every vendor, person and number is made up (fixed seed, so the files are the same on every run). The set covers
what the pdf adapter has to handle:
- typed invoices with a text layer (sent as text);
- scanned invoices and a receipt: pages rendered to images, slightly rotated, no text layer (sent as images);
- a mixed document: a typed invoice followed by a scanned delivery note (text page + image page);
- a 14-page invoice whose total is on the last page (split into units of 10 pages: `#p1-10`, `#p11-14`).
`labels.csv` holds the true values, for checking the results by hand or with a script.
"""

from __future__ import annotations

import csv
import io
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageFilter

HERE = Path(__file__).parent
OUT = HERE / "docs"
SEED = 20261202
PAGE_W, PAGE_H = 595, 842  # A4 in points
ROWS_PER_PAGE = 28


@dataclass
class Line:
    description: str
    qty: int
    unit_price: Decimal

    @property
    def amount(self) -> Decimal:
        return self.qty * self.unit_price


@dataclass
class Invoice:
    file: str
    kind: str  # invoice | receipt
    vendor: str
    vendor_address: str
    customer: str
    number: str
    issued: date
    currency: str
    vat_rate: Decimal
    lines: list[Line] = field(default_factory=list)
    scanned: bool = False

    @property
    def subtotal(self) -> Decimal:
        return sum((ln.amount for ln in self.lines), Decimal(0))

    @property
    def vat(self) -> Decimal:
        return (self.subtotal * self.vat_rate).quantize(Decimal("0.01"))

    @property
    def total(self) -> Decimal:
        return self.subtotal + self.vat


VENDORS = [
    ("Kestrel Paper Co.", "14 Mill Road, Leeds LS2 7HY, United Kingdom", "GBP"),
    ("Bluefen Electrical Ltd", "3 Harbour Street, Cork T12 X2V4, Ireland", "EUR"),
    ("Halden Freight GmbH", "Lagerstrasse 21, 20457 Hamburg, Germany", "EUR"),
    ("Marlow & Pike Printing", "88 Queen Street, Bristol BS1 4LP, United Kingdom", "GBP"),
    ("Ostro Software OU", "Parnu mnt 50, 10119 Tallinn, Estonia", "EUR"),
    ("Cedar Ridge Supply Inc.", "2150 Pine Avenue, Portland, OR 97205, USA", "USD"),
    ("Orchard Lane Catering", "7 Orchard Lane, Bath BA1 2QP, United Kingdom", "GBP"),
]
CUSTOMERS = ["Greywater Studio Ltd", "Pelican Clinic BV", "Arbor Analytics LLC", "Tidepool Design OU"]
ITEMS = [
    ("A4 copy paper, 80 g, box of 5 reams", "24.90"),
    ("Toner cartridge, black", "61.50"),
    ("Cable tray 2 m, galvanised", "18.75"),
    ("LED panel 600x600, 36 W", "42.00"),
    ("Pallet transport, Hamburg - Rotterdam", "310.00"),
    ("Customs handling fee", "45.00"),
    ("Business cards, 500 pcs", "38.00"),
    ("Roll-up banner 85x200 cm", "129.00"),
    ("Software licence, annual, per seat", "96.00"),
    ("Support hours", "75.00"),
    ("Office chair, mesh back", "189.00"),
    ("Desk lamp, LED", "34.50"),
    ("Lunch buffet, per person", "16.50"),
    ("Coffee service, per person", "4.20"),
]


def build_set(rng: random.Random) -> list[Invoice]:
    specs = [
        ("invoice-kestrel-0417.pdf", "invoice", 0, 4, False),
        ("invoice-bluefen-2291.pdf", "invoice", 1, 6, False),
        ("invoice-ostro-0098.pdf", "invoice", 4, 2, False),
        ("invoice-cedar-55102.pdf", "invoice", 5, 9, False),
        ("scans/halden-freight-7731.pdf", "invoice", 2, 3, True),
        ("scans/marlow-pike-1205.pdf", "invoice", 3, 5, True),
        ("scans/bluefen-2304.pdf", "invoice", 1, 2, True),
        ("scans/receipt-orchard-lane.pdf", "receipt", 6, 3, True),
    ]
    out = []
    for file, kind, v, n_lines, scanned in specs:
        out.append(_invoice(rng, file, kind, v, n_lines, scanned))
    out.append(_invoice(rng, "mixed/kestrel-0422-with-delivery-note.pdf", "invoice", 0, 5, False))
    out.append(_invoice(rng, "long/halden-freight-annual-statement.pdf", "invoice", 2, 14 * ROWS_PER_PAGE - 20, False))
    return out


def _invoice(rng: random.Random, file: str, kind: str, v: int, n_lines: int, scanned: bool) -> Invoice:
    vendor, address, currency = VENDORS[v]
    issued = date(2026, 1, 5) + timedelta(days=rng.randrange(300))
    prefix = "R" if kind == "receipt" else "INV"
    inv = Invoice(
        file,
        kind,
        vendor,
        address,
        rng.choice(CUSTOMERS),
        f"{prefix}-{issued.year}-{rng.randrange(1000, 9999)}",
        issued,
        currency,
        Decimal("0.20") if currency == "GBP" else Decimal("0.21") if currency == "EUR" else Decimal(0),
        scanned=scanned,
    )
    pool = ITEMS[12:] if kind == "receipt" else ITEMS[:12]
    for _ in range(n_lines):
        name, price = rng.choice(pool)
        inv.lines.append(Line(name, rng.randrange(1, 12), Decimal(price)))
    return inv


# --- PDF writing by hand: no dates or random ids, so every run makes the same bytes ------------------------------


class Page:
    """Text and rules drawn by hand, or a whole-page JPEG (a scanned page: no text layer)."""

    def __init__(self, jpeg: tuple[bytes, int, int] | None = None) -> None:
        self.ops: list[str] = []
        self.jpeg = jpeg  # (data, width, height)
        if jpeg is not None:
            self.ops.append(f"q {PAGE_W} 0 0 {PAGE_H} 0 0 cm /Im1 Do Q")

    def text(self, x: float, y: float, s: str, size: int = 10, bold: bool = False) -> None:
        s = s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        self.ops.append(f"BT /{'F2' if bold else 'F1'} {size} Tf {x:.1f} {y:.1f} Td ({s}) Tj ET")

    def right(self, x: float, y: float, s: str, size: int = 10, bold: bool = False) -> None:
        self.text(x - len(s) * size * 0.52, y, s, size, bold)  # rough Helvetica width: digits are 0.556 em

    def rule(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self.ops.append(f"0.5 w {x1:.1f} {y1:.1f} m {x2:.1f} {y2:.1f} l S")


def pdf_bytes(pages: list[Page]) -> bytes:
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
    ]
    kids = []
    for page in pages:
        stream = "\n".join(page.ops).encode("latin-1")
        kids.append(f"{len(objects) + 1} 0 R")
        xobject = f" /XObject << /Im1 {len(objects) + 3} 0 R >>" if page.jpeg else ""
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >>{xobject} >> /Contents {len(objects) + 2} 0 R >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        if page.jpeg:
            data, w, h = page.jpeg
            head = (
                f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceGray "
                f"/BitsPerComponent 8 /Filter /DCTDecode /Length {len(data)} >>\nstream\n"
            )
            objects.append(head.encode() + data + b"\nendstream")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(pages)} >>".encode()
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{n} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def money(x: Decimal) -> str:
    return f"{x:,.2f}"


def invoice_pages(inv: Invoice) -> list[Page]:
    pages: list[Page] = []
    chunks = [inv.lines[i : i + ROWS_PER_PAGE] for i in range(0, len(inv.lines), ROWS_PER_PAGE)] or [[]]
    title = "RECEIPT" if inv.kind == "receipt" else "INVOICE"
    for n, chunk in enumerate(chunks, start=1):
        p = Page()
        p.text(50, 790, inv.vendor, 16, bold=True)
        p.text(50, 772, inv.vendor_address, 9)
        p.text(430, 790, title, 18, bold=True)
        p.text(430, 770, f"No. {inv.number}", 10)
        p.text(430, 756, f"Date: {inv.issued:%d %b %Y}", 10)
        if len(chunks) > 1:
            p.text(430, 742, f"Page {n} of {len(chunks)}", 9)
        if n == 1:
            p.text(50, 730, "Bill to:", 9, bold=True)
            p.text(50, 716, inv.customer, 10)
        y = 680
        p.text(50, y, "Description", 9, bold=True)
        p.right(390, y, "Qty", 9, bold=True)
        p.right(470, y, "Unit price", 9, bold=True)
        p.right(545, y, f"Amount ({inv.currency})", 9, bold=True)
        p.rule(50, y - 5, 545, y - 5)
        for ln in chunk:
            y -= 18
            p.text(50, y, ln.description, 9)
            p.right(390, y, str(ln.qty), 9)
            p.right(470, y, money(ln.unit_price), 9)
            p.right(545, y, money(ln.amount), 9)
        if n == len(chunks):
            y -= 14
            p.rule(330, y, 545, y)
            for label, value, bold in (
                ("Subtotal", inv.subtotal, False),
                (f"VAT {inv.vat_rate * 100:.0f}%", inv.vat, False),
                (f"Total {inv.currency}", inv.total, True),
            ):
                y -= 16
                p.text(330, y, label, 10, bold=bold)
                p.right(545, y, money(value), 10, bold=bold)
            if inv.kind == "invoice":
                p.text(50, 60, "Payment due within 30 days. Thank you for your business.", 8)
        else:
            p.text(50, 60, "Continued on the next page.", 8)
        pages.append(p)
    return pages


def delivery_note_page(inv: Invoice) -> Page:
    p = Page()
    p.text(50, 790, inv.vendor, 14, bold=True)
    p.text(50, 760, "DELIVERY NOTE", 16, bold=True)
    p.text(50, 740, f"For invoice {inv.number}, delivered {inv.issued + timedelta(days=2):%d %b %Y}", 10)
    y = 700
    for ln in inv.lines:
        p.text(50, y, f"{ln.qty} x {ln.description}", 10)
        y -= 18
    p.text(50, y - 30, "Received in good condition. Signature: ______________", 10)
    return p


def scan_pages(pages: list[Page], rng: random.Random) -> list[Page]:
    """Render each page at 150 dpi, tilt it a little, soften and tint it: image-only pages like a scanner's."""
    doc = pdfium.PdfDocument(pdf_bytes(pages))
    out = []
    for i in range(len(doc)):
        page = doc[i]
        img = page.render(scale=150 / 72).to_pil().convert("L")
        page.close()
        img = img.rotate(rng.uniform(-1.2, 1.2), expand=False, fillcolor=255, resample=Image.BICUBIC)
        img = img.filter(ImageFilter.GaussianBlur(0.6)).point(lambda v: 40 + v * 0.8)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=70)
        out.append(Page(jpeg=(buf.getvalue(), img.width, img.height)))
    doc.close()
    return out


def main() -> None:
    rng = random.Random(SEED)
    invoices = build_set(rng)
    for inv in invoices:
        path = OUT / inv.file
        path.parent.mkdir(parents=True, exist_ok=True)
        pages = invoice_pages(inv)
        if inv.scanned:
            pages = scan_pages(pages, rng)
        if inv.file.startswith("mixed/"):
            pages += scan_pages([delivery_note_page(inv)], rng)  # typed invoice + scanned delivery note
        path.write_bytes(pdf_bytes(pages))
    with (HERE / "labels.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "file",
                "document_type",
                "vendor",
                "invoice_number",
                "invoice_date",
                "currency",
                "total",
                "line_count",
                "pages",
                "scanned",
            ]
        )
        for inv in invoices:
            with pdfium.PdfDocument(OUT / inv.file) as doc:
                pages = len(doc)
            w.writerow(
                [
                    inv.file,
                    inv.kind,
                    inv.vendor,
                    inv.number,
                    inv.issued.isoformat(),
                    inv.currency,
                    f"{inv.total:.2f}",
                    len(inv.lines),
                    pages,
                    "yes" if inv.scanned else "no",
                ]
            )
    print(f"{len(invoices)} documents in {OUT.relative_to(Path.cwd()) if OUT.is_relative_to(Path.cwd()) else OUT}")


if __name__ == "__main__":
    main()
