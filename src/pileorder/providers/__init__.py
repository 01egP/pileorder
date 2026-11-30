"""Model providers by name. OpenAI, dry-run and fake providers arrive with the run engine."""

from __future__ import annotations

from pileorder.interfaces import ModelProvider
from pileorder.plugins import Registry

PROVIDERS: Registry[ModelProvider] = Registry("model provider")
PROVIDERS.register_planned("anthropic", "anthropic provider", "a later version")

__all__ = ["PROVIDERS"]
