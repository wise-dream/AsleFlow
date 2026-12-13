"""The bot is private: only Telegram users on ALLOWED_USER_IDS may use it, and
only in a private chat with the bot. (In a group, an operator's /posts would
show their posts and channels to everyone in the group.)

The prototype served anyone, which on a deployed instance would have let
strangers spend the owner's OpenAI budget and post to connected channels.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.types import Chat, TelegramObject, Update, User

from bot.i18n import translator_for

logger = logging.getLogger(__name__)


class AccessMiddleware(BaseMiddleware):
    def __init__(self, allowed_user_ids: frozenset[int]) -> None:
        self._allowed = allowed_user_ids

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        sender: User | None = data.get("event_from_user")
        if sender is None or sender.is_bot:
            return None  # channel posts, service updates: nothing to handle
        chat: Chat | None = data.get("event_chat")
        if chat is not None and chat.type != ChatType.PRIVATE:
            return None  # groups and channels: stay silent
        if sender.id in self._allowed:
            return await handler(event, data)

        logger.warning("denied update from user %s", sender.id)
        t = translator_for((sender.language_code or "")[:2])
        if isinstance(event, Update):
            if event.message is not None and event.message.chat.type == "private":
                await event.message.answer(t("access.denied"))
            elif event.callback_query is not None:
                await event.callback_query.answer(t("access.denied"), show_alert=True)
        return None
