"""Chooses the reply language: the operator's choice, else Telegram's
language_code, else DEFAULT_LOCALE. Exposes `t` (Translator) to handlers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from bot.i18n import Translator, load_catalogs


class I18nMiddleware(BaseMiddleware):
    def __init__(self, default_locale: str) -> None:
        self._default = default_locale

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        catalogs = load_catalogs()
        user = data.get("user")
        sender = data.get("event_from_user")
        locale = user.language if user is not None and user.language else None
        if locale is None and sender is not None and sender.language_code:
            code = sender.language_code[:2]
            locale = code if code in catalogs else None
        data["t"] = Translator(locale or self._default, catalogs)
        return await handler(event, data)
