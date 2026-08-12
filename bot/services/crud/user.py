"""Operators (Telegram users on the allowlist)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from bot.models import User


async def get_or_create_user(
    session: AsyncSession, *, telegram_id: int, name: str, username: str | None
) -> User:
    user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
    if user is None:
        # ON CONFLICT: two first updates from the same person can race.
        await session.execute(
            pg_insert(User)
            .values(telegram_id=telegram_id, name=name[:255], username=username)
            .on_conflict_do_nothing(index_elements=[User.telegram_id])
        )
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if user is None:  # pragma: no cover - the row was inserted or already present
            raise RuntimeError(f"user {telegram_id} vanished during registration")
        return user
    if user.name != name[:255] or user.username != username:
        user.name = name[:255]
        user.username = username
    return user


async def set_language(session: AsyncSession, user: User, language: str) -> None:
    user.language = language
    await session.flush()


async def set_timezone(session: AsyncSession, user: User, timezone: str) -> None:
    user.timezone = timezone
    await session.flush()
