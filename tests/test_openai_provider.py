"""OpenAI provider against a stub client: request shape, answer parsing, error mapping. No key, no network."""

from __future__ import annotations

import asyncio
import json
from types import MappingProxyType, SimpleNamespace

import httpx2
import openai
import pytest

from pileorder.errors import ConfigError, ProviderError
from pileorder.job import JobCompiler
from pileorder.models import ChunkRequest, ImagePart, ModelSpec, TextPart, UnitPayload
from pileorder.providers import OpenAIProvider, create_provider

MODEL = ModelSpec(provider="openai", name="gpt-6-luna", image_max_side=768)
SCHEMA = MappingProxyType({"type": "object", "properties": {"items": {"type": "array"}}})


def _request() -> ChunkRequest:
    payloads = (
        UnitPayload("u1", (TextPart("Unit id: u1"), ImagePart(b"\x89PNG", "image/png"))),
        UnitPayload("u2", (TextPart("Unit id: u2"), ImagePart(b"\xff\xd8", "image/jpeg"))),
    )
    return ChunkRequest("c1", MappingProxyType({"u1": "a.png", "u2": "b.jpg"}), payloads, "Label it.", SCHEMA)


def _completion(content=None, *, refusal=None, finish="stop", usage=(120, 30)):
    message = SimpleNamespace(content=content, refusal=refusal)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish)],
        usage=SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]),
    )


class StubClient:
    def __init__(self, answer=None, error: Exception | None = None) -> None:
        self.answer = answer
        self.error = error
        self.params: dict | None = None
        self.closed = False
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **params):
        self.params = params
        if self.error is not None:
            raise self.error
        return self.answer

    async def close(self):
        self.closed = True


def _send(provider: OpenAIProvider):
    return asyncio.run(provider.send(_request()))


def test_request_has_strict_schema_static_system_prompt_and_inline_images():
    items = [{"id": "u1", "title": "a"}, {"id": "u2", "title": "b"}]
    client = StubClient(_completion(json.dumps({"items": items})))
    response = _send(OpenAIProvider(MODEL, client=client))

    p = client.params
    assert p["model"] == "gpt-6-luna"
    assert "temperature" not in p and "reasoning_effort" not in p  # model defaults unless the config sets them
    assert p["messages"][0] == {"role": "system", "content": "Label it."}
    parts = p["messages"][1]["content"]
    assert [x["type"] for x in parts] == ["text", "image_url", "text", "image_url"]
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
    fmt = p["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    assert type(fmt["json_schema"]["schema"]) is dict  # plain, serialisable

    assert response.items == tuple(items)
    assert (response.usage.input_tokens, response.usage.output_tokens) == (120, 30)
    assert response.problem is None


def test_temperature_and_reasoning_effort_are_sent_when_set():
    client = StubClient(_completion('{"items": []}'))
    model = ModelSpec(provider="openai", name="gpt-6-luna", image_max_side=768, temperature=0.2, reasoning_effort="low")
    _send(OpenAIProvider(model, client=client))
    assert client.params["temperature"] == 0.2 and client.params["reasoning_effort"] == "low"


@pytest.mark.parametrize(
    ("completion", "problem"),
    [
        (_completion(refusal="no"), "model refused: no"),
        (_completion("", finish="stop"), "empty response"),
        (_completion("{not json"), "response is not valid JSON"),
        (_completion('{"rows": []}'), "response has no 'items' list"),
        (_completion('{"items": [', finish="length"), "response cut off"),
        (_completion(None, finish="content_filter"), "response stopped by the content filter"),
    ],
)
def test_a_bad_answer_is_a_response_with_a_reason_not_an_exception(completion, problem):
    response = _send(OpenAIProvider(MODEL, client=StubClient(completion)))
    assert response.items == ()
    assert response.problem.startswith(problem)
    assert response.usage.input_tokens == 120  # tokens of a failed answer are still counted


def _status_error(cls, status: int, body=None):
    request = httpx2.Request("POST", "https://api.example/v1/chat/completions")
    return cls("boom", response=httpx2.Response(status, request=request), body=body)


@pytest.mark.parametrize(
    ("error", "transient"),
    [
        (_status_error(openai.RateLimitError, 429), True),
        (_status_error(openai.InternalServerError, 500), True),
        (_status_error(openai.BadRequestError, 400), True),  # e.g. one image the API rejects
        (openai.APIConnectionError(request=httpx2.Request("POST", "https://api.example")), True),
        (_status_error(openai.AuthenticationError, 401), False),
        (_status_error(openai.PermissionDeniedError, 403), False),
        (_status_error(openai.NotFoundError, 404), False),
        (_status_error(openai.RateLimitError, 429, {"code": "insufficient_quota"}), False),
    ],
)
def test_sdk_errors_map_to_request_level_or_job_level(error, transient):
    with pytest.raises(ProviderError) as info:
        _send(OpenAIProvider(MODEL, client=StubClient(error=error)))
    assert info.value.transient is transient
    assert "OpenAI API error" in str(info.value)


def test_missing_key_is_a_config_error(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="OPENAI_API_KEY is not set"):
        OpenAIProvider(MODEL)


def test_provider_is_created_from_the_config(monkeypatch, write_config):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    spec = JobCompiler().compile_file(write_config())
    provider = create_provider(spec.model)
    assert isinstance(provider, OpenAIProvider) and provider.model.name == "test-model"
    asyncio.run(provider.aclose())


def test_aclose_closes_the_client():
    client = StubClient()
    asyncio.run(OpenAIProvider(MODEL, client=client).aclose())
    assert client.closed
