"""Sample report: cost estimate, report data, renderers (markdown; HTML is planned)."""

from __future__ import annotations

from pileorder.interfaces import ReportRenderer
from pileorder.plugins import Registry
from pileorder.report.builder import ReportBuilder
from pileorder.report.cost import CostEstimator
from pileorder.report.renderers import MarkdownRenderer

RENDERERS: Registry[ReportRenderer] = Registry("report format")
RENDERERS.register("md", MarkdownRenderer)
RENDERERS.register_planned("html", "HTML report with thumbnails", "a later version")

__all__ = ["RENDERERS", "CostEstimator", "MarkdownRenderer", "ReportBuilder"]
