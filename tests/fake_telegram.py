"""A fake Telegram Bot API HTTP server.

The bot under test talks to it through aiogram's real aiohttp session, so the
tests exercise aiogram's own error mapping (429 -> TelegramRetryAfter, 5xx ->
TelegramServerError, timeouts -> TelegramNetworkError, ...), not mocks of it.

Failures are scripted per method. A scripted `delay` first *records the
message as sent* and then answers too late: exactly the ambiguous case where
the message is in the channel but the client never learns it.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import (
    AcceptedGiftTypes,
    ChatFullInfo,
    ChatMemberAdministrator,
    ChatMemberMember,
    ChatMemberOwner,
    User,
)
from aiohttp import web
from aiohttp.test_utils import TestServer

BOT_ID = 4242
BOT_TOKEN = f"{BOT_ID}:TEST-token-for-the-fake-api-server-000"


@dataclass
class Error:
    status: int
    description: str
    retry_after: int | None = None


@dataclass
class Delay:
    """Record the message as sent, then answer after `seconds`."""

    seconds: float


@dataclass
class SentMessage:
    chat_id: int
    text: str
    message_id: int
    parse_mode: str | None


@dataclass
class FakeTelegram:
    scripts: dict[str, deque[Error | Delay]] = field(default_factory=lambda: defaultdict(deque))
    sent: list[SentMessage] = field(default_factory=list)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    chats: dict[int, dict[str, Any]] = field(default_factory=dict)
    members: dict[tuple[int, int], dict[str, Any]] = field(default_factory=dict)
    _ids: itertools.count = field(default_factory=lambda: itertools.count(1000))
    server: TestServer | None = None
    _bots: list[Bot] = field(default_factory=list)

    # -- scripting -----------------------------------------------------------
    def script(self, method: str, *steps: Error | Delay) -> None:
        self.scripts[method].extend(steps)

    def add_channel(self, chat_id: int, title: str, username: str | None = None) -> None:
        info = ChatFullInfo(
            id=chat_id,
            type="channel",
            title=title,
            username=username,
            accent_color_id=0,
            max_reaction_count=11,
            accepted_gift_types=AcceptedGiftTypes(
                unlimited_gifts=False,
                limited_gifts=False,
                unique_gifts=False,
                premium_subscription=False,
                gifts_from_channels=False,
            ),
        )
        self.chats[chat_id] = info.model_dump(mode="json", exclude_none=True)

    def set_member(self, chat_id: int, user_id: int, role: str, *, can_post: bool = True) -> None:
        user = User(id=user_id, is_bot=user_id == BOT_ID, first_name=f"u{user_id}")
        if role == "owner":
            member: Any = ChatMemberOwner(user=user, is_anonymous=False)
        elif role == "admin":
            member = ChatMemberAdministrator(
                user=user,
                can_be_edited=False,
                is_anonymous=False,
                can_manage_chat=True,
                can_delete_messages=False,
                can_manage_video_chats=False,
                can_restrict_members=False,
                can_promote_members=False,
                can_change_info=False,
                can_invite_users=False,
                can_post_stories=False,
                can_edit_stories=False,
                can_delete_stories=False,
                can_send_welcome_messages=False,
                can_post_messages=can_post,
            )
        else:
            member = ChatMemberMember(user=user)
        self.members[(chat_id, user_id)] = member.model_dump(mode="json", exclude_none=True)

    def methods(self, name: str) -> list[dict[str, Any]]:
        return [params for method, params in self.calls if method == name]

    def texts_to(self, chat_id: int) -> list[str]:
        return [m.text for m in self.sent if m.chat_id == chat_id]

    # -- server --------------------------------------------------------------
    async def start(self) -> None:
        app = web.Application()
        app.router.add_post("/bot{token}/{method}", self._handle)
        self.server = TestServer(app)
        await self.server.start_server()

    async def close(self) -> None:
        for bot in self._bots:
            await bot.session.close()
        if self.server is not None:
            await self.server.close()

    @property
    def base_url(self) -> str:
        assert self.server is not None
        return str(self.server.make_url("")).rstrip("/")

    def bot(self, *, timeout: float = 5) -> Bot:
        session = AiohttpSession(api=TelegramAPIServer.from_base(self.base_url), timeout=timeout)
        # Same defaults as production (bot.app.create_bot).
        bot = Bot(BOT_TOKEN, session=session, default=DefaultBotProperties(parse_mode="HTML"))
        self._bots.append(bot)
        return bot

    async def _handle(self, request: web.Request) -> web.Response:
        method = request.match_info["method"]
        params = dict(await request.post())
        self.calls.append((method, params))
        step = self.scripts[method].popleft() if self.scripts[method] else None

        if isinstance(step, Error):
            body: dict[str, Any] = {
                "ok": False,
                "error_code": step.status,
                "description": step.description,
            }
            if step.retry_after is not None:
                body["parameters"] = {"retry_after": step.retry_after}
            return web.json_response(body, status=step.status)

        result = self._result(method, params)
        if isinstance(step, Delay):
            await asyncio.sleep(step.seconds)
        return web.json_response({"ok": True, "result": result})

    def _result(self, method: str, params: dict[str, Any]) -> Any:
        method = method.lower()
        if method == "sendmessage":
            chat_id = int(params["chat_id"])
            message_id = next(self._ids)
            self.sent.append(
                SentMessage(chat_id, params["text"], message_id, params.get("parse_mode"))
            )
            return _message(chat_id, message_id, params["text"])
        if method == "editmessagetext":
            return _message(
                int(params.get("chat_id", 1)), int(params.get("message_id", 1)), params["text"]
            )
        if method == "getme":
            return {
                "id": BOT_ID,
                "is_bot": True,
                "first_name": "AsleFlow",
                "username": "asleflow_test_bot",
            }
        if method == "getchat":
            chat_id = int(params["chat_id"])
            if chat_id not in self.chats:
                raise web.HTTPBadRequest(
                    text=json.dumps(
                        {
                            "ok": False,
                            "error_code": 400,
                            "description": "Bad Request: chat not found",
                        }
                    ),
                    content_type="application/json",
                )
            return self.chats[chat_id]
        if method == "getchatmember":
            key = (int(params["chat_id"]), int(params["user_id"]))
            if key in self.members:
                return self.members[key]
            return {"status": "left", "user": {"id": key[1], "is_bot": False, "first_name": "x"}}
        return True


def _message(chat_id: int, message_id: int, text: str) -> dict[str, Any]:
    return {
        "message_id": message_id,
        "date": int(time.time()),
        "chat": {"id": chat_id, "type": "channel" if chat_id < 0 else "private"},
        "text": text,
    }
