"""OpenAI-compatible client, against a fake HTTP server (no real API calls)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from bot.services.ai import AIError, Length, OpenAIService, PostRequest, Style, build_messages


class FakeOpenAI:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.reply: tuple[int, dict] = (200, completion("Hello!"))
        self.delay = 0.0
        self.server: TestServer | None = None

    async def handler(self, request: web.Request) -> web.Response:
        self.requests.append({"auth": request.headers.get("Authorization"), **await request.json()})
        await asyncio.sleep(self.delay)
        status, body = self.reply
        return web.json_response(body, status=status)

    async def models(self, request: web.Request) -> web.Response:
        ok = request.headers.get("Authorization") == "Bearer sk-test"
        return web.json_response({"data": []}, status=200 if ok else 401)


def completion(text: str, finish: str = "stop") -> dict:
    return {
        "model": "gpt-test-2026",
        "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 80},
    }


@pytest.fixture
async def fake_openai() -> AsyncIterator[FakeOpenAI]:
    fake = FakeOpenAI()
    app = web.Application()
    app.router.add_post("/v1/chat/completions", fake.handler)
    app.router.add_get("/v1/models", fake.models)
    fake.server = TestServer(app)
    await fake.server.start_server()
    yield fake
    await fake.server.close()


def service(fake: FakeOpenAI, **kw) -> OpenAIService:
    base = str(fake.server.make_url("/v1"))
    params = {"api_key": "sk-test", "model": "gpt-test", "base_url": base, "timeout_seconds": 2}
    return OpenAIService(**(params | kw))


async def test_request_and_parsed_response(fake_openai):
    request = PostRequest(
        topic="AsleFlow 0.2", style=Style.FORMAL, length=Length.SHORT, language="ru"
    )
    result = await service(fake_openai).generate_post(request)

    [sent] = fake_openai.requests
    assert sent["auth"] == "Bearer sk-test"
    assert sent["model"] == "gpt-test"
    assert sent["max_completion_tokens"] == 800
    assert "temperature" not in sent  # unset: some models accept only the default
    assert sent["messages"] == build_messages(request)
    assert (result.text, result.model, result.prompt_tokens, result.completion_tokens) == (
        "Hello!",
        "gpt-test-2026",
        120,
        80,
    )
    assert result.truncated is False


async def test_temperature_is_sent_when_configured(fake_openai):
    await service(fake_openai, temperature=0.3).generate_post(PostRequest(topic="x"))
    assert fake_openai.requests[0]["temperature"] == 0.3


async def test_truncated_output_is_flagged(fake_openai):
    fake_openai.reply = (200, completion("cut off", finish="length"))
    assert (await service(fake_openai).generate_post(PostRequest(topic="x"))).truncated


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (401, {"error": {"message": "bad key"}}, "auth"),
        (429, {"error": {"message": "quota"}}, "rate_limited"),
        (500, {"error": {"message": "oops"}}, "provider_error"),
        (400, {"error": {"message": "unknown model"}}, "bad_request"),
        (200, {"choices": []}, "bad_response"),
        (200, completion("   "), "empty_response"),
    ],
)
async def test_errors_are_explicit(fake_openai, status, body, code):
    fake_openai.reply = (status, body)
    with pytest.raises(AIError) as info:
        await service(fake_openai).generate_post(PostRequest(topic="x"))
    assert info.value.code == code


async def test_timeout(fake_openai):
    fake_openai.delay = 1.5
    with pytest.raises(AIError) as info:
        await service(fake_openai, timeout_seconds=0.5).generate_post(PostRequest(topic="x"))
    assert info.value.code == "timeout"


async def test_without_key_ai_is_off_and_never_fakes_text(fake_openai):
    ai = service(fake_openai, api_key=None)
    assert ai.enabled is False
    with pytest.raises(AIError) as info:
        await ai.generate_post(PostRequest(topic="x"))
    assert info.value.code == "not_configured"
    assert fake_openai.requests == []
    assert await ai.check() is False


async def test_check(fake_openai):
    assert await service(fake_openai).check() is True
    assert await service(fake_openai, api_key="sk-wrong").check() is False


def test_prompt_forbids_invented_facts_and_markup():
    system, user = build_messages(PostRequest(topic="Release", notes="mention the changelog"))
    assert "Do not invent facts" in system["content"]
    assert "Markdown" in system["content"]
    assert "Topic: Release" in user["content"]
    assert "mention the changelog" in user["content"]
    assert json.dumps(build_messages(PostRequest(topic="x", language="ru"))).count("Russian") == 1
