"""Posts and the operator-side state transitions.

Every function takes the operator's `user_id` and only touches posts of that
operator's channels. (In the 2025 prototype post ownership was checked through
the workflow, so manual posts, which have none, could not be opened at all,
and channel callbacks were not checked at all.)

Transitions are single conditional UPDATEs, so they cannot interleave badly
with the publisher, which claims posts with row locks: an edit either lands
before the claim (and is published) or fails with InvalidStateError.
"""

from __future__ import annotations

import enum
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.models import Post, PostSource, PostStatus, SocialAccount
from bot.services.publishing.delivery import validate_text

TOPIC_MAX = 200
MAX_SCHEDULE_AHEAD = timedelta(days=366)
# "Publish now" is computed on the client side of a round trip; allow that much lag.
PAST_TOLERANCE = timedelta(minutes=2)

EDITABLE = frozenset({PostStatus.DRAFT, PostStatus.SCHEDULED, PostStatus.FAILED})
SCHEDULABLE = frozenset({PostStatus.DRAFT, PostStatus.SCHEDULED, PostStatus.FAILED})


class PostError(Exception):
    code = "post_error"


class PostNotFoundError(PostError):
    code = "not_found"


class InvalidStateError(PostError):
    code = "invalid_state"

    def __init__(self, status: PostStatus) -> None:
        super().__init__(status.value)
        self.status = status


class InvalidInputError(PostError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AccountUnavailableError(PostError):
    code = "account_not_found"


class ChannelInvalidError(PostError):
    """The bot may not post to the channel (last rights check failed)."""

    code = "channel_invalid"


class ResolveAction(enum.StrEnum):
    PUBLISHED = "published"  # the operator saw the message in the channel
    RETRY = "retry"  # the operator checked: it is not there; send again
    DRAFT = "draft"  # take it back for editing


def _owned(user_id: int) -> Select[tuple[int]]:
    return select(SocialAccount.id).where(SocialAccount.user_id == user_id)


def _check_content(content: str) -> str:
    if problem := validate_text(content):
        raise InvalidInputError(problem)
    return content


def _check_topic(topic: str) -> str:
    topic = " ".join(topic.split())
    if not topic:
        raise InvalidInputError("empty_topic")
    return topic[:TOPIC_MAX]


def topic_from_content(content: str) -> str:
    first_line = next((line for line in content.splitlines() if line.strip()), "")
    topic = " ".join(first_line.split())
    return (topic[: TOPIC_MAX - 1] + "…") if len(topic) > TOPIC_MAX else topic


async def get_post(session: AsyncSession, user_id: int, post_id: int) -> Post:
    post = await session.scalar(
        select(Post)
        .where(Post.id == post_id, Post.social_account_id.in_(_owned(user_id)))
        .options(selectinload(Post.social_account))
        .execution_options(populate_existing=True)
    )
    if post is None:
        raise PostNotFoundError
    return post


async def list_posts(
    session: AsyncSession, user_id: int, *, limit: int = 20, offset: int = 0
) -> list[Post]:
    result = await session.scalars(
        select(Post)
        .where(Post.social_account_id.in_(_owned(user_id)))
        .options(selectinload(Post.social_account))
        .order_by(Post.created_at.desc(), Post.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result)


async def count_by_status(session: AsyncSession, user_id: int) -> Counter[PostStatus]:
    rows = await session.execute(
        select(Post.status, func.count(Post.id))
        .where(Post.social_account_id.in_(_owned(user_id)))
        .group_by(Post.status)
    )
    return Counter({status: count for status, count in rows.all()})


async def create_post(
    session: AsyncSession,
    user_id: int,
    *,
    account_id: int,
    content: str,
    topic: str | None = None,
    source: PostSource = PostSource.MANUAL,
    ai_model: str | None = None,
) -> Post:
    account = await session.scalar(
        select(SocialAccount).where(
            SocialAccount.id == account_id, SocialAccount.user_id == user_id
        )
    )
    if account is None:
        raise AccountUnavailableError
    if not account.is_valid:
        raise ChannelInvalidError
    content = _check_content(content)
    post = Post(
        social_account_id=account.id,
        topic=_check_topic(topic if topic else topic_from_content(content)),
        content=content,
        source=source,
        ai_model=ai_model,
        status=PostStatus.DRAFT,
    )
    session.add(post)
    await session.flush()
    return await get_post(session, user_id, post.id)


async def _transition(
    session: AsyncSession,
    user_id: int,
    post_id: int,
    allowed: frozenset[PostStatus],
    values: dict[str, Any],
) -> Post:
    changed = await session.scalar(
        update(Post)
        .where(
            Post.id == post_id,
            Post.social_account_id.in_(_owned(user_id)),
            Post.status.in_(allowed),
        )
        .values(**values, updated_at=func.now())
        .returning(Post.id)
        .execution_options(synchronize_session=False)
    )
    post = await get_post(session, user_id, post_id)  # raises PostNotFoundError
    if changed is None:
        raise InvalidStateError(post.status)
    return post


async def update_content(session: AsyncSession, user_id: int, post_id: int, content: str) -> Post:
    return await _transition(
        session, user_id, post_id, EDITABLE, {"content": _check_content(content)}
    )


async def update_topic(session: AsyncSession, user_id: int, post_id: int, topic: str) -> Post:
    return await _transition(session, user_id, post_id, EDITABLE, {"topic": _check_topic(topic)})


def check_schedule_time(when: datetime, now: datetime) -> datetime:
    if when.tzinfo is None:
        raise ValueError("schedule time must be timezone-aware")
    if when < now - PAST_TOLERANCE:
        raise InvalidInputError("in_past")
    if when > now + MAX_SCHEDULE_AHEAD:
        raise InvalidInputError("too_far")
    return max(when, now)


async def schedule_post(
    session: AsyncSession, user_id: int, post_id: int, *, when: datetime, now: datetime
) -> Post:
    when = check_schedule_time(when, now)
    await _require_valid_channel(session, user_id, post_id)
    return await _transition(
        session,
        user_id,
        post_id,
        SCHEDULABLE,
        {
            "status": PostStatus.SCHEDULED,
            "scheduled_time": when,
            "next_attempt_at": when,
            "attempts": 0,
            "last_error": None,
        },
    )


async def unschedule_post(session: AsyncSession, user_id: int, post_id: int) -> Post:
    return await _transition(
        session,
        user_id,
        post_id,
        frozenset({PostStatus.SCHEDULED}),
        {"status": PostStatus.DRAFT, "next_attempt_at": None},
    )


async def to_draft(session: AsyncSession, user_id: int, post_id: int) -> Post:
    return await _transition(
        session,
        user_id,
        post_id,
        frozenset({PostStatus.FAILED, PostStatus.SCHEDULED}),
        {"status": PostStatus.DRAFT, "next_attempt_at": None},
    )


async def resolve_unknown(
    session: AsyncSession, user_id: int, post_id: int, action: str, *, now: datetime
) -> Post:
    """The operator decides what an `unknown` result was."""
    unknown = frozenset({PostStatus.UNKNOWN})
    if action == ResolveAction.PUBLISHED:
        values: dict[str, Any] = {
            "status": PostStatus.PUBLISHED,
            "published_at": now,
            "last_error": None,
        }
    elif action == ResolveAction.RETRY:
        await _require_valid_channel(session, user_id, post_id)
        values = {
            "status": PostStatus.SCHEDULED,
            "scheduled_time": now,
            "next_attempt_at": now,
            "attempts": 0,
        }
    elif action == ResolveAction.DRAFT:
        values = {"status": PostStatus.DRAFT, "next_attempt_at": None}
    else:
        raise ValueError(f"unknown action {action!r}")
    return await _transition(session, user_id, post_id, unknown, values)


async def _require_valid_channel(session: AsyncSession, user_id: int, post_id: int) -> None:
    """Refuse to queue a post for a channel whose last rights check failed. (If
    the channel goes bad after this, the publisher fails the post unsent.)"""
    post = await get_post(session, user_id, post_id)
    if not post.social_account.is_valid:
        raise ChannelInvalidError


async def delete_post(session: AsyncSession, user_id: int, post_id: int) -> None:
    """One conditional DELETE. If the publisher holds the row (claim in
    progress), the DELETE waits for it and then re-checks the status, so a post
    that is being sent is never deleted out from under the publisher."""
    deleted = await session.scalar(
        delete(Post)
        .where(
            Post.id == post_id,
            Post.social_account_id.in_(_owned(user_id)),
            Post.status != PostStatus.PUBLISHING,
        )
        .returning(Post.id)
        .execution_options(synchronize_session=False)
    )
    if deleted is None:
        post = await get_post(session, user_id, post_id)  # raises PostNotFoundError
        raise InvalidStateError(post.status)
