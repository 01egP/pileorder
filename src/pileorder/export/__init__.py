"""Exporters by format: csv, json, jsonl (M1); review sheet and database are planned."""

from __future__ import annotations

from pileorder.export.files import CsvExporter, JsonExporter, JsonLinesExporter
from pileorder.interfaces import Exporter
from pileorder.plugins import Registry

EXPORTERS: Registry[Exporter] = Registry("export format")
EXPORTERS.register("csv", CsvExporter)
EXPORTERS.register("json", JsonExporter)
EXPORTERS.register("jsonl", JsonLinesExporter)
EXPORTERS.register_planned("review", "review sheet (review.csv)", "M2")
EXPORTERS.register_planned("db", "database export", "M2")

__all__ = ["EXPORTERS", "CsvExporter", "JsonExporter", "JsonLinesExporter"]
