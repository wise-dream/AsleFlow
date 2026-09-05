"""Publishing targets (Telegram channels). Every query is scoped to the owner."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.models import Post, PostStatus, SocialAccount

TELEGRAM = "telegram"
TITLE_MAX = 100


class AccountBusyError(Exception):
    """A post of this account is being sent right now."""


async def list_accounts(session: AsyncSession, user_id: int) -> list[SocialAccount]:
    result = await session.scalars(
        select(SocialAccount)
        .where(SocialAccount.user_id == user_id)
        .order_by(SocialAccount.created_at, SocialAccount.id)
    )
    return list(result)


async def get_account(session: AsyncSession, user_id: int, account_id: int) -> SocialAccount | None:
    return await session.scalar(
        select(SocialAccount).where(
            SocialAccount.id == account_id, SocialAccount.user_id == user_id
        )
    )


async def upsert_telegram_channel(
    session: AsyncSession,
    *,
    user_id: int,
    chat_id: int,
    title: str,
    username: str | None,
    checked_at: datetime,
) -> tuple[SocialAccount, bool]:
    """Connect a channel, or refresh it if it is already connected."""
    account = await session.scalar(
        select(SocialAccount).where(
            SocialAccount.user_id == user_id,
            SocialAccount.platform == TELEGRAM,
            SocialAccount.chat_id == chat_id,
        )
    )
    created = account is None
    if account is None:
        # The Telegram title is the default name; after that the name is the
        # operator's (rename), and checks or reconnects do not overwrite it.
        account = SocialAccount(
            user_id=user_id, platform=TELEGRAM, chat_id=chat_id, title=title[:TITLE_MAX]
        )
        session.add(account)
    account.username = username
    account.is_valid = True
    account.last_error = None
    account.rights_checked_at = checked_at
    await session.flush()
    return account, created


async def rename_account(
    session: AsyncSession, user_id: int, account_id: int, title: str
) -> SocialAccount | None:
    account = await get_account(session, user_id, account_id)
    if account is None:
        return None
    account.title = title[:TITLE_MAX]
    await session.flush()
    return account


async def record_check(
    session: AsyncSession,
    account: SocialAccount,
    *,
    ok: bool,
    error: str | None,
    checked_at: datetime,
) -> None:
    account.is_valid = ok
    account.last_error = None if ok else error
    account.rights_checked_at = checked_at
    await session.flush()


async def delete_account(session: AsyncSession, user_id: int, account_id: int) -> bool:
    """Delete a channel and its posts, unless one of them is being sent.

    The channel's post rows are locked first. A claim in progress makes this
    wait and then shows up as `publishing`; once the rows are locked, the
    publisher (SKIP LOCKED) cannot claim them before the delete commits."""
    account = await get_account(session, user_id, account_id)
    if account is None:
        return False
    statuses = await session.scalars(
        select(Post.status).where(Post.social_account_id == account.id).with_for_update()
    )
    if PostStatus.PUBLISHING in set(statuses):
        raise AccountBusyError
    await session.delete(account)
    await session.flush()
    return True
