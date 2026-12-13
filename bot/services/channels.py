"""Checks that the bot and the operator may post to a channel."""

from __future__ import annotations

from dataclasses import dataclass

from aiogram import Bot
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.types import ChatMemberAdministrator, ChatMemberOwner


class ChannelCheckError(Exception):
    """`code` is an i18n-friendly reason: not_found, not_channel, bot_not_admin,
    bot_cannot_post, user_not_admin, user_cannot_post, telegram_error.
    `telegram_error` means the check itself failed and proves nothing."""

    INCONCLUSIVE = frozenset({"telegram_error"})

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code if detail is None else f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class ChannelInfo:
    chat_id: int
    title: str
    username: str | None


async def verify_channel(bot: Bot, chat_id: int, user_telegram_id: int) -> ChannelInfo:
    """Ask Telegram (not the client) whether the bot can post to `chat_id` and
    whether the operator is an admin there who may post. The 2025 prototype
    trusted a forwarded message and checked neither."""
    try:
        chat = await bot.get_chat(chat_id)
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        raise ChannelCheckError("not_found", str(exc)) from exc
    except TelegramAPIError as exc:  # timeout, flood control, 5xx: says nothing
        raise ChannelCheckError("telegram_error", str(exc)) from exc
    if chat.type != ChatType.CHANNEL:
        raise ChannelCheckError("not_channel")

    try:
        bot_member = await bot.get_chat_member(chat_id, bot.id)
        user_member = await bot.get_chat_member(chat_id, user_telegram_id)
    except TelegramAPIError as exc:
        raise ChannelCheckError("telegram_error", str(exc)) from exc

    if not isinstance(bot_member, ChatMemberAdministrator):
        raise ChannelCheckError("bot_not_admin")
    if not bot_member.can_post_messages:
        raise ChannelCheckError("bot_cannot_post")

    if isinstance(user_member, ChatMemberAdministrator):
        if not user_member.can_post_messages:
            raise ChannelCheckError("user_cannot_post")
    elif not isinstance(user_member, ChatMemberOwner):
        raise ChannelCheckError("user_not_admin")

    return ChannelInfo(chat_id=chat.id, title=chat.title or str(chat.id), username=chat.username)
