"""One database session per update, committed when the handler is done.

If the handler fails in a Telegram call (showing the result: an edit, a toast,
a reply), its database work is still committed. The operator may already have
seen "Moved to drafts", and Telegram may even have applied the edit before the
error, so rolling back would make the database disagree with what the operator
was told; e.g. an "unscheduled" post could still be published. Telegram calls
that are part of a decision (channel rights checks) are caught by their
service and never reach this point.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramAPIError
from aiogram.types import TelegramObject
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)


class DatabaseSessionMiddleware(BaseMiddleware):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with self._sessions() as session:
            data["session"] = session
            try:
                result = await handler(event, data)
            except TelegramAPIError as exc:
                await session.commit()
                logger.warning("telegram call failed after the handler's changes: %r", exc)
                return None
            except Exception:
                await session.rollback()
                raise
            await session.commit()
            return result
