"""Exporters by format. CSV / JSON arrive with the export stage; review sheet and database are planned."""

from __future__ import annotations

from pileorder.interfaces import Exporter
from pileorder.plugins import Registry

EXPORTERS: Registry[Exporter] = Registry("export format")
EXPORTERS.register_planned("review", "review sheet (review.csv)", "M2")
EXPORTERS.register_planned("db", "database export", "M2")

__all__ = ["EXPORTERS"]
