"""Exporters by format: csv, json, jsonl, review sheet and database; deliveries of what changed (`delivery.py`)."""

from __future__ import annotations

from pileorder.export.db import DbExporter
from pileorder.export.files import CsvExporter, JsonExporter, JsonLinesExporter
from pileorder.export.review import ReviewExporter
from pileorder.interfaces import Exporter
from pileorder.plugins import Registry

EXPORTERS: Registry[Exporter] = Registry("export format")
EXPORTERS.register("csv", CsvExporter)
EXPORTERS.register("json", JsonExporter)
EXPORTERS.register("jsonl", JsonLinesExporter)
EXPORTERS.register("review", ReviewExporter)
EXPORTERS.register("db", DbExporter)

__all__ = ["EXPORTERS", "CsvExporter", "DbExporter", "JsonExporter", "JsonLinesExporter", "ReviewExporter"]
