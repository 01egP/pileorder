"""Sample report: cost estimate and renderers. Markdown arrives with the report stage; HTML is planned."""

from __future__ import annotations

from pileorder.interfaces import ReportRenderer
from pileorder.plugins import Registry

RENDERERS: Registry[ReportRenderer] = Registry("report format")
RENDERERS.register_planned("html", "HTML report with thumbnails", "M1.5")

__all__ = ["RENDERERS"]
