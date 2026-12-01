"""Model providers by name. Every factory takes the job's `ModelSpec`."""

from __future__ import annotations

from pileorder.interfaces import ModelProvider
from pileorder.models import ModelSpec
from pileorder.plugins import Registry
from pileorder.providers.dry_run import DryRunProvider
from pileorder.providers.fake import FakeProvider
from pileorder.providers.openai_chat import OpenAIProvider

PROVIDERS: Registry[ModelProvider] = Registry("model provider")
PROVIDERS.register("openai", OpenAIProvider)
PROVIDERS.register("fake", lambda model: FakeProvider())
PROVIDERS.register("dry-run", lambda model: DryRunProvider(model.name))
PROVIDERS.register_planned("anthropic", "anthropic provider", "a later version")


def create_provider(model: ModelSpec) -> ModelProvider:
    return PROVIDERS.create(model.provider, model)


__all__ = ["PROVIDERS", "DryRunProvider", "FakeProvider", "OpenAIProvider", "create_provider"]
