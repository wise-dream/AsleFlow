"""More end-to-end flows: AI drafting, editing, custom times, channel
management, notifications, the publisher loop and the healthcheck."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from sqlalchemy import select

from bot import healthcheck
from bot.keyboards.callbacks import AccountCb, NewPostCb, PostCb, ScheduleCb
from bot.models import Post, PostSource, PostStatus, SocialAccount
from bot.notifications import make_notifier
from bot.services.ai import OpenAIService
from bot.services.publishing import PostUpdate, PublisherRunner
from db.connection import create_engine, ping
from tests.fake_telegram import BOT_ID
from tests.test_handlers import ALICE, Harness, connected


@pytest.fixture
async def fake_llm() -> AsyncIterator[str]:
    async def completions(request: web.Request) -> web.Response:
        body = await request.json()
        topic = body["messages"][1]["content"].splitlines()[0]
        return web.json_response(
            {
                "model": "gpt-fake",
                "choices": [
                    {"message": {"content": f"Draft about {topic}"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", completions)
    server = TestServer(app)
    await server.start_server()
    yield str(server.make_url("/v1"))
    await server.close()


async def test_ai_draft_is_reviewed_then_saved(fake_tg, sessions, clock, fake_llm):
    h = Harness(fake_tg, sessions, clock)
    h.dp["ai"] = OpenAIService(api_key="sk-test", model="gpt-fake", base_url=fake_llm)
    account = await connected(h)

    await h.send(ALICE, "/new")
    await h.press(ALICE, NewPostCb(action="account", value=str(account.id)).pack())
    await h.press(ALICE, NewPostCb(action="ai").pack())
    await h.send(ALICE, "AsleFlow 0.2 release")
    await h.press(ALICE, NewPostCb(action="style", value="formal").pack())
    await h.press(ALICE, NewPostCb(action="generate").pack())
    assert "Draft about Topic: AsleFlow 0.2 release" in h.last_text(ALICE)
    assert await h.one(select(Post)) == []  # nothing is stored before review

    await h.press(ALICE, NewPostCb(action="save").pack())
    [post] = await h.one(select(Post))
    assert (post.source, post.ai_model, post.status) == (
        PostSource.AI,
        "gpt-fake",
        PostStatus.DRAFT,
    )
    assert post.topic == "AsleFlow 0.2 release"


async def test_edit_text_and_custom_time(fake_tg, sessions, clock):
    h = Harness(fake_tg, sessions, clock)
    account = await connected(h)
    async with h.sessions() as s, s.begin():
        post = Post(social_account_id=account.id, topic="t", content="old text")
        s.add(post)

    await h.press(ALICE, PostCb(action="edit", id=post.id).pack())
    await h.send(ALICE, "new text")
    await h.press(ALICE, ScheduleCb(id=post.id, preset="custom").pack())
    await h.send(ALICE, "not a time")
    assert "could not read that time" in h.last_text(ALICE)
    await h.send(ALICE, "+90m")

    [stored] = await h.one(select(Post))
    assert stored.content == "new text"
    assert stored.status is PostStatus.SCHEDULED
    assert stored.next_attempt_at == clock() + timedelta(minutes=90)


async def test_channel_management(fake_tg, sessions, clock):
    h = Harness(fake_tg, sessions, clock)
    account = await connected(h)
    fake_tg.add_channel(account.chat_id, "Renamed upstream")
    fake_tg.set_member(account.chat_id, ALICE, "owner")
    fake_tg.set_member(account.chat_id, BOT_ID, "admin", can_post=False)

    await h.press(ALICE, AccountCb(action="check", id=account.id).pack())
    [acc] = await h.one(select(SocialAccount))
    assert acc.is_valid is False and "may not post" in acc.last_error

    fake_tg.set_member(account.chat_id, BOT_ID, "admin", can_post=True)
    await h.press(ALICE, AccountCb(action="check", id=account.id).pack())
    [acc] = await h.one(select(SocialAccount))
    assert acc.is_valid is True and acc.title == "Renamed upstream"

    await h.press(ALICE, AccountCb(action="rename", id=account.id).pack())
    await h.send(ALICE, "My channel")
    await h.press(ALICE, AccountCb(action="delete_yes", id=account.id).pack())
    assert await h.one(select(SocialAccount)) == []


async def test_notifier_texts_and_buttons(fake_tg):
    notify = make_notifier(fake_tg.bot(), "en")
    base = {"owner_telegram_id": 7, "owner_language": "ru", "topic": "<T>", "channel_title": "C"}
    await notify(PostUpdate(post_id=1, status=PostStatus.PUBLISHED, **base))
    await notify(PostUpdate(post_id=2, status=PostStatus.UNKNOWN, error="Request timeout", **base))
    await notify(PostUpdate(post_id=3, status=PostStatus.SCHEDULED, **base))  # not notified
    sent = fake_tg.methods("sendMessage")
    assert len(sent) == 2
    assert sent[0]["text"].startswith("✅ Пост #1 «&lt;T&gt;»")
    assert "rs:2:published" in sent[1]["reply_markup"]


class CountingPublisher:
    def __init__(self, fail_first: bool = False) -> None:
        self.cycles = 0
        self.fail_first = fail_first

    async def run_cycle(self) -> None:
        self.cycles += 1
        if self.fail_first and self.cycles == 1:
            raise RuntimeError("database restarted")
        await asyncio.sleep(0.01)


async def test_runner_survives_errors_writes_heartbeat_and_stops(tmp_path):
    heartbeat = tmp_path / "beat"
    publisher = CountingPublisher(fail_first=True)
    runner = PublisherRunner(publisher, interval_seconds=0.02, heartbeat_path=str(heartbeat))  # type: ignore[arg-type]
    runner.start()
    await asyncio.sleep(0.2)
    await runner.stop(grace_seconds=2)
    assert publisher.cycles >= 3 and heartbeat.exists()
    stopped_at = publisher.cycles
    await asyncio.sleep(0.05)
    assert publisher.cycles == stopped_at


def test_healthcheck(tmp_path, monkeypatch):
    beat = tmp_path / "beat"
    monkeypatch.setenv("HEARTBEAT_PATH", str(beat))
    monkeypatch.setenv("PUBLISH_POLL_SECONDS", "30")
    assert healthcheck.main() == 1  # no heartbeat yet
    beat.touch()
    assert healthcheck.main() == 0
    old = time.time() - 600
    os.utime(beat, (old, old))
    assert healthcheck.main() == 1


async def test_engine_factory(database_url):
    engine = create_engine(database_url, pool_size=1)
    await ping(engine)
    await engine.dispose()
