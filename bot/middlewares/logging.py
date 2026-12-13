"""Logs one line per update: type, sender id and handling time. Message text
is never logged (it may be a draft post)."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Update, User

logger = logging.getLogger("bot.updates")


class UpdateLoggingMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        update_id = event.update_id if isinstance(event, Update) else None
        kind = event.event_type if isinstance(event, Update) else type(event).__name__
        sender: User | None = data.get("event_from_user")
        started = time.monotonic()
        try:
            return await handler(event, data)
        except Exception:
            logger.exception("update %s (%s) from %s failed", update_id, kind, sender and sender.id)
            raise
        finally:
            logger.info(
                "update %s (%s) from %s handled in %.3fs",
                update_id,
                kind,
                sender and sender.id,
                time.monotonic() - started,
            )
