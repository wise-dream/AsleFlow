"""End-to-end through the real aiogram Dispatcher: middlewares, routers, FSM,
real PostgreSQL, and the fake Telegram HTTP API."""

from __future__ import annotations

import itertools
import json
from datetime import UTC, datetime

import pytest
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Chat, ChatShared, Message, Update, User
from sqlalchemy import select

from bot.app import build_dispatcher
from bot.config import Settings
from bot.keyboards.callbacks import LangCb, NewPostCb, PostCb, ResolveCb, ScheduleCb
from bot.keyboards.menus import CHANNEL_REQUEST_ID
from bot.models import Post, PostStatus, SocialAccount
from bot.models import User as DbUser
from bot.services.ai import OpenAIService
from tests.fake_telegram import BOT_ID, BOT_TOKEN, FakeTelegram

ALICE, BOB, STRANGER = 1, 2, 666
CHAT = -100555
_ids = itertools.count(1)


class Harness:
    def __init__(self, fake: FakeTelegram, sessions, clock) -> None:
        settings = Settings(
            _env_file=None,
            bot_token=BOT_TOKEN,
            allowed_user_ids=f"{ALICE},{BOB}",
            database_url="postgresql+asyncpg://unused/x",
        )
        ai = OpenAIService(api_key=None, model="gpt-test")
        self.fake = fake
        self.bot = fake.bot()
        self.dp = build_dispatcher(
            settings=settings, sessions=sessions, storage=MemoryStorage(), ai=ai, clock=clock
        )
        self.sessions = sessions

    async def send(
        self, user_id: int, text: str | None = None, *, chat: Chat | None = None, **extra: object
    ) -> None:
        message = Message(
            message_id=next(_ids),
            date=datetime.now(UTC),
            chat=chat or Chat(id=user_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name=f"op{user_id}", language_code="en"),
            text=text,
            **extra,
        )
        await self.dp.feed_update(self.bot, Update(update_id=next(_ids), message=message))

    async def press(self, user_id: int, data: str) -> None:
        query = CallbackQuery(
            id=str(next(_ids)),
            from_user=User(id=user_id, is_bot=False, first_name=f"op{user_id}", language_code="en"),
            chat_instance="ci",
            data=data,
            message=Message(
                message_id=next(_ids),
                date=datetime.now(UTC),
                chat=Chat(id=user_id, type="private"),
                text="previous screen",
            ),
        )
        await self.dp.feed_update(self.bot, Update(update_id=next(_ids), callback_query=query))

    def texts(self, chat_id: int) -> list[str]:
        """Texts sent or edited into `chat_id`, in the order the bot sent them."""
        return [
            params["text"]
            for method, params in self.fake.calls
            if method in ("sendMessage", "editMessageText")
            and int(params.get("chat_id", chat_id)) == chat_id
        ]

    def last_text(self, chat_id: int) -> str:
        return self.texts(chat_id)[-1]

    def alerts(self) -> list[str]:
        return [p.get("text", "") for p in self.fake.methods("answerCallbackQuery")]

    async def one(self, stmt):
        async with self.sessions() as s:
            return (await s.scalars(stmt)).all()


@pytest.fixture
async def h(fake_tg, sessions, clock) -> Harness:
    return Harness(fake_tg, sessions, clock)


async def onboard(h: Harness, user_id: int = ALICE) -> None:
    await h.send(user_id, "/start")
    await h.press(user_id, LangCb(code="en").pack())


async def test_strangers_are_turned_away_and_not_registered(h):
    await h.send(STRANGER, "/start")
    await h.press(STRANGER, PostCb(action="view", id=1).pack())
    assert h.texts(STRANGER) == ["🔒 This bot is private."]
    assert "🔒 This bot is private." in h.alerts()
    assert await h.one(select(DbUser)) == []


async def test_start_registers_and_sets_language(h):
    await h.send(ALICE, "/start")
    [user] = await h.one(select(DbUser))
    assert user.telegram_id == ALICE and user.language is None
    assert "Choose a language" in h.last_text(ALICE)

    await h.press(ALICE, LangCb(code="ru").pack())
    [user] = await h.one(select(DbUser))
    assert user.language == "ru"
    assert h.last_text(ALICE).startswith("👋 Привет")


async def test_connect_channel_checks_rights_with_telegram(h):
    await onboard(h)
    h.fake.add_channel(CHAT, "Release notes", "release_notes")
    h.fake.set_member(CHAT, ALICE, "owner")
    h.fake.set_member(CHAT, BOT_ID, "member")  # the client said "bot is admin"; Telegram says no

    shared = ChatShared(request_id=CHANNEL_REQUEST_ID, chat_id=CHAT, title="Release notes")
    await h.send(ALICE, chat_shared=shared)
    assert "not an admin" in h.last_text(ALICE)
    assert await h.one(select(SocialAccount)) == []

    h.fake.set_member(CHAT, BOT_ID, "admin", can_post=True)
    await h.send(ALICE, chat_shared=shared)
    [account] = await h.one(select(SocialAccount))
    assert (account.chat_id, account.title, account.is_valid) == (CHAT, "Release notes", True)
    assert "connected" in h.last_text(ALICE)


async def connected(h: Harness, user_id: int = ALICE) -> SocialAccount:
    await onboard(h, user_id)
    async with h.sessions() as s, s.begin():
        user = (await s.scalars(select(DbUser).where(DbUser.telegram_id == user_id))).one()
        account = SocialAccount(user_id=user.id, chat_id=CHAT - user_id, title=f"chan{user_id}")
        s.add(account)
    return account


async def test_manual_post_from_draft_to_schedule(h, clock):
    account = await connected(h)
    await h.send(ALICE, "📝 New post")
    await h.press(ALICE, NewPostCb(action="account", value=str(account.id)).pack())
    assert "AI drafting is off" in h.last_text(ALICE)  # no key: said, not faked
    await h.press(ALICE, NewPostCb(action="manual").pack())
    await h.send(ALICE, "Big news\nAsleFlow 0.2 is out <b>today</b>")

    [post] = await h.one(select(Post))
    assert post.status is PostStatus.DRAFT
    assert post.content == "Big news\nAsleFlow 0.2 is out <b>today</b>"
    assert "&lt;b&gt;today&lt;/b&gt;" in h.last_text(ALICE)  # shown escaped in the card

    await h.press(ALICE, PostCb(action="schedule", id=post.id).pack())
    await h.press(ALICE, ScheduleCb(id=post.id, preset="now").pack())
    [post] = await h.one(select(Post))
    assert post.status is PostStatus.SCHEDULED and post.next_attempt_at == clock()


async def test_menu_button_is_not_swallowed_by_a_dialog(h):
    account = await connected(h)
    await h.send(ALICE, "/new")
    await h.press(ALICE, NewPostCb(action="account", value=str(account.id)).pack())
    await h.press(ALICE, NewPostCb(action="manual").pack())
    # Text that merely mentions a menu word becomes the post (the prototype's
    # substring matching opened the accounts screen instead).
    await h.send(ALICE, "Our accounts and posts are now synced")
    [post] = await h.one(select(Post))
    assert post.content == "Our accounts and posts are now synced"

    await h.press(ALICE, PostCb(action="edit", id=post.id).pack())
    await h.send(ALICE, "🗂 Posts")  # leaves the edit dialog
    await h.send(ALICE, "this must not become the post text")
    [post] = await h.one(select(Post))
    assert post.content == "Our accounts and posts are now synced"
    assert "I did not understand" in h.last_text(ALICE)


async def test_callbacks_cannot_touch_someone_elses_post(h):
    alice_account = await connected(h, ALICE)
    await onboard(h, BOB)
    async with h.sessions() as s, s.begin():
        post = Post(social_account_id=alice_account.id, topic="t", content="alice's")
        s.add(post)

    for action in ("view", "delete_yes", "edit"):
        await h.press(BOB, PostCb(action=action, id=post.id).pack())
    await h.press(BOB, ScheduleCb(id=post.id, preset="now").pack())

    [stored] = await h.one(select(Post))
    assert (stored.content, stored.status) == ("alice's", PostStatus.DRAFT)
    assert h.alerts().count("Post not found.") == 4


async def test_unknown_post_is_resolved_by_the_operator(h):
    account = await connected(h)
    async with h.sessions() as s, s.begin():
        post = Post(social_account_id=account.id, topic="t", content="x", status=PostStatus.UNKNOWN)
        s.add(post)
    await h.press(ALICE, PostCb(action="view", id=post.id).pack())
    card = h.last_text(ALICE)
    assert "Result unknown" in card and "never re-sends" in card
    markup = json.dumps(h.fake.methods("editMessageText")[-1].get("reply_markup", ""))
    assert "It is in the channel" in markup

    await h.press(ALICE, ResolveCb(id=post.id, action="published").pack())
    [stored] = await h.one(select(Post))
    assert stored.status is PostStatus.PUBLISHED
