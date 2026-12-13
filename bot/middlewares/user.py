"""Loads (or registers) the operator and puts it into handler data as `user`."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from aiogram.types import User as TelegramUser

from bot.services.crud.user import get_or_create_user


class UserMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        sender: TelegramUser = data["event_from_user"]
        data["user"] = await get_or_create_user(
            data["session"],
            telegram_id=sender.id,
            name=sender.full_name,
            username=sender.username,
        )
        return await handler(event, data)
