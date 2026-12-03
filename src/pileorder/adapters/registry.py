"""Input adapters by name. Planned adapters are registered as stubs that name their milestone."""

from __future__ import annotations

from pileorder.adapters.csv_rows import CsvRowsAdapter
from pileorder.adapters.images import ImagesAdapter
from pileorder.adapters.pdf import PdfAdapter
from pileorder.interfaces import InputAdapter
from pileorder.plugins import Registry

ADAPTERS: Registry[InputAdapter] = Registry("input adapter")
ADAPTERS.register("images", ImagesAdapter)
ADAPTERS.register("pdf", PdfAdapter)
ADAPTERS.register("csv", CsvRowsAdapter)
