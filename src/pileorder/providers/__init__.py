"""Model providers by name: fake and dry-run (M1); OpenAI arrives with the output stage."""

from __future__ import annotations

from pileorder.interfaces import ModelProvider
from pileorder.plugins import Registry
from pileorder.providers.dry_run import DryRunProvider
from pileorder.providers.fake import FakeProvider

PROVIDERS: Registry[ModelProvider] = Registry("model provider")
PROVIDERS.register("fake", FakeProvider)
PROVIDERS.register("dry-run", DryRunProvider)
PROVIDERS.register_planned("anthropic", "anthropic provider", "a later version")

__all__ = ["PROVIDERS", "DryRunProvider", "FakeProvider"]
