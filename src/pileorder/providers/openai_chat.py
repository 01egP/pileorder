"""OpenAI provider: Chat Completions with strict structured output (JSON Schema) and image input.

Transport retries (429, 5xx, timeouts, connection errors) are the SDK's: exponential backoff that honours
`retry-after`. What is still failing after them is mapped to the engine's error classes:

- a problem with one request (still rate-limited, server error, an input the API rejects) →
  `ProviderError(transient=True)`: the units of that request are retried in smaller requests;
- a problem with the whole job (bad key, no access to the model, unknown model, no quota left) →
  `ProviderError(transient=False)`: the run stops, units stay `pending`.

A refusal, cut-off or unparseable answer is not an exception: it comes back as a `ProviderResponse` with the
reason, so only that request's units are retried.
"""

from __future__ import annotations

import base64
import json
import os
import time
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

import openai

from pileorder.errors import ConfigError, ProviderError
from pileorder.models import ChunkRequest, ImagePart, ModelSpec, ProviderResponse, TextPart, Usage

API_KEY_ENV = "OPENAI_API_KEY"
DEFAULT_MAX_RETRIES = 5
DEFAULT_TIMEOUT_S = 180.0

_JOB_LEVEL_ERRORS = (openai.AuthenticationError, openai.PermissionDeniedError, openai.NotFoundError)


class OpenAIProvider:
    name = "openai"
    capabilities = MappingProxyType({"vision": True, "strict_schema": True, "batch": False})

    def __init__(
        self,
        model: ModelSpec,
        *,
        client: Any | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        """`client` — an `AsyncOpenAI`-compatible object (tests pass a stub); by default one is made from
        the `OPENAI_API_KEY` environment variable."""
        self.model = model
        if client is None:
            api_key = os.environ.get(API_KEY_ENV, "").strip()
            if not api_key:
                raise ConfigError(
                    f"{API_KEY_ENV} is not set. Put it in the environment or in a .env file next to the job "
                    "config (see .env.example), or use --dry-run to estimate without a key."
                )
            client = openai.AsyncOpenAI(api_key=api_key, max_retries=max_retries, timeout=timeout_s)
        self.client = client

    async def send(self, request: ChunkRequest) -> ProviderResponse:
        params: dict[str, Any] = {
            "model": self.model.name,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": [_content_part(p) for payload in request.payloads for p in payload.parts]},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "units", "strict": True, "schema": _plain(request.response_schema)},
            },
        }
        # Sent only when the config sets them, so every model gets a request it accepts by default.
        if self.model.temperature is not None:
            params["temperature"] = self.model.temperature
        if self.model.reasoning_effort is not None:
            params["reasoning_effort"] = self.model.reasoning_effort

        started = time.monotonic()
        try:
            completion = await self.client.chat.completions.create(**params)
        except openai.APIError as e:
            raise _provider_error(e) from e
        return parse_completion(completion, latency_s=time.monotonic() - started)

    async def aclose(self) -> None:
        close = getattr(self.client, "close", None)
        if close is not None:
            await close()


def parse_completion(completion: Any, *, latency_s: float = 0.0) -> ProviderResponse:
    """Chat completion → `ProviderResponse`. Never raises for a bad answer: the reason goes into the response."""
    usage = Usage(
        getattr(completion.usage, "prompt_tokens", 0) or 0,
        getattr(completion.usage, "completion_tokens", 0) or 0,
    )
    if not completion.choices:
        return ProviderResponse((), usage, error="response has no choices", latency_s=latency_s)
    choice = completion.choices[0]
    message = choice.message
    finish = choice.finish_reason

    def failed(**kwargs: str) -> ProviderResponse:
        return ProviderResponse((), usage, finish_reason=finish, latency_s=latency_s, **kwargs)

    if getattr(message, "refusal", None):
        return failed(refusal=message.refusal)
    if finish == "length":
        return failed(error="response cut off at the output token limit (try a smaller chunk_size)")
    if finish == "content_filter":
        return failed(error="response stopped by the content filter")
    if not message.content:
        return failed(error="empty response")
    try:
        data = json.loads(message.content)
    except json.JSONDecodeError:
        return failed(error="response is not valid JSON")
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return failed(error="response has no 'items' list")
    return ProviderResponse(
        tuple(i for i in items if isinstance(i, dict)), usage, finish_reason=finish, latency_s=latency_s
    )


def _provider_error(e: openai.APIError) -> ProviderError:
    status = getattr(e, "status_code", None)
    message = getattr(e, "message", None) or str(e)
    where = f"OpenAI API error{f' {status}' if status else ''}: {message}"
    if isinstance(e, _JOB_LEVEL_ERRORS):
        return ProviderError(where, transient=False)
    if isinstance(e, openai.RateLimitError) and getattr(e, "code", None) == "insufficient_quota":
        return ProviderError(f"{where} (no quota left on this API key)", transient=False)
    return ProviderError(where, transient=True)


def _content_part(part: TextPart | ImagePart) -> dict[str, Any]:
    if isinstance(part, TextPart):
        return {"type": "text", "text": part.text}
    data = base64.b64encode(part.data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{part.mime};base64,{data}"}}


def _plain(value: Any) -> Any:
    """Read-only mappings → plain dicts, so the SDK can serialise the schema."""
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value
