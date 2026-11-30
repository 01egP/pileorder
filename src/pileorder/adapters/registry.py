"""Input adapters by name. Planned adapters are registered as stubs that name their milestone."""

from __future__ import annotations

from pileorder.adapters.images import ImagesAdapter
from pileorder.interfaces import InputAdapter
from pileorder.plugins import Registry

ADAPTERS: Registry[InputAdapter] = Registry("input adapter")
ADAPTERS.register("images", ImagesAdapter)
ADAPTERS.register_planned("pdf", "pdf input", "M2")
ADAPTERS.register_planned("csv", "spreadsheet rows (csv input)", "M2")
