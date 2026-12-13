"""Scheduled publishing with explicit delivery outcomes.

One cycle:

1. Expire stale claims. A post left in `publishing` longer than the lease
   (the process died mid-send) becomes `unknown`: the message may be in the
   channel, so it is never re-sent automatically. Due posts that may no longer
   be sent (the channel lost the bot's rights, or the operator was removed from
   the allowlist) fail without a request.
2. Claim one due post. `SELECT ... FOR UPDATE SKIP LOCKED` moves it to
   `publishing` with a fresh claim token and writes an attempt row, in one
   committed transaction *before* the request goes out. Concurrent publishers
   (another task, a second replica) never claim the same post.
3. Send it.
4. Finalize, fenced by the claim token. If the claim expired meanwhile and
   the post was moved on, the late result is recorded on the attempt row but
   does not overwrite the post. A late *success* still resolves the post to
   `published` if no newer attempt has started; otherwise the operator is
   warned that the channel may have two copies. Steps 2-4 repeat up to the
   batch size. Each step uses its own short transaction; no session spans a
   network call. Lock order everywhere: post row, then attempt rows.

Guarantee: a post is sent automatically at most once per scheduling round.
A duplicate is possible only after a person chooses "publish again" for an
`unknown` post. Exactly-once delivery is not claimed: Telegram offers no
idempotency key and no way for a bot to read its channel's history.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from aiogram import Bot
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.models import AttemptOutcome, Post, PostStatus, PublicationAttempt, SocialAccount, User
from bot.services.publishing.delivery import DeliveryResult, classify_exception, validate_text

logger = logging.getLogger(__name__)

CLAIM_EXPIRED_CODE = "claim_expired"
CHANNEL_INVALID_CODE = "channel_invalid"
OWNER_REMOVED_CODE = "owner_not_allowed"


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class PublisherConfig:
    batch_size: int = 10
    max_attempts: int = 5
    claim_lease: timedelta = timedelta(minutes=5)
    retry_base: timedelta = timedelta(seconds=30)
    retry_max: timedelta = timedelta(hours=1)
    request_timeout: int = 30
    # Telegram ids allowed to operate the bot. Posts of anyone else are not
    # sent. None disables the check (tests that do not care about it).
    allowed_owner_ids: frozenset[int] | None = None


@dataclass(frozen=True, slots=True)
class Claim:
    post_id: int
    attempt_id: int
    attempt_no: int
    token: uuid.UUID
    chat_id: int
    content: str


@dataclass(frozen=True, slots=True)
class PostUpdate:
    """What happened to a post; handed to the notifier."""

    post_id: int
    status: PostStatus
    owner_telegram_id: int
    owner_language: str | None
    topic: str
    channel_title: str
    error: str | None = None
    # Telegram confirmed an attempt after the post had moved on: the message
    # exists, and the post may have been (or be about to be) sent again.
    late_sent: bool = False


@dataclass(slots=True)
class CycleReport:
    expired: list[int] = field(default_factory=list)
    claimed: int = 0
    published: int = 0
    failed: int = 0
    retried: int = 0
    unknown: int = 0
    fenced: int = 0

    def count(self, status: PostStatus) -> None:
        if status is PostStatus.PUBLISHED:
            self.published += 1
        elif status is PostStatus.FAILED:
            self.failed += 1
        elif status is PostStatus.SCHEDULED:
            self.retried += 1
        elif status is PostStatus.UNKNOWN:
            self.unknown += 1


Notifier = Callable[[PostUpdate], Awaitable[None]]


class Publisher:
    def __init__(
        self,
        bot: Bot,
        sessions: async_sessionmaker[AsyncSession],
        config: PublisherConfig,
        *,
        clock: Callable[[], datetime] = utcnow,
        notifier: Notifier | None = None,
    ) -> None:
        self._bot = bot
        self._sessions = sessions
        self._config = config
        self._clock = clock
        self._notifier = notifier

    async def run_cycle(
        self,
        *,
        stopping: Callable[[], bool] | None = None,
        progress: Callable[[], None] | None = None,
    ) -> CycleReport:
        """`stopping` is checked before each claim, so shutdown does not wait for
        a whole batch; `progress` is called after each post (heartbeat)."""
        report = CycleReport()
        now = self._clock()
        expired = await self.expire_stale_claims(now)
        report.expired = [u.post_id for u in expired]
        for upd in expired:
            await self._notify(upd)
        allowed = self._config.allowed_owner_ids
        for upd in await self.fail_unsendable(now):
            report.failed += 1
            if allowed is None or upd.owner_telegram_id in allowed:
                await self._notify(upd)

        # Claim one post at a time, right before sending it. Claiming a whole
        # batch up front would let the last posts in the batch outlive their
        # lease while still waiting their turn.
        for _ in range(self._config.batch_size):
            if stopping is not None and stopping():
                break
            claims = await self.claim_due(self._clock(), limit=1)
            if not claims:
                break
            claim = claims[0]
            report.claimed += 1
            result = await self._deliver(claim)
            upd = await self._finalize(claim, result)
            if progress is not None:
                progress()
            if upd is None:
                report.fenced += 1
                continue
            if upd.late_sent:
                report.fenced += 1
                await self._notify(upd)
                continue
            report.count(upd.status)
            if upd.status is not PostStatus.SCHEDULED:  # retries are not worth a message
                await self._notify(upd)
        if report.claimed or report.expired:
            logger.info(
                "publish cycle: claimed=%d published=%d retry=%d failed=%d unknown=%d "
                "expired=%d fenced=%d",
                report.claimed,
                report.published,
                report.retried,
                report.failed,
                report.unknown,
                len(report.expired),
                report.fenced,
            )
        return report

    # -- step 1 -------------------------------------------------------------
    async def expire_stale_claims(self, now: datetime) -> list[PostUpdate]:
        deadline = now - self._config.claim_lease
        message = "The publisher stopped before Telegram's answer was recorded."
        async with self._sessions() as session, session.begin():
            rows = (
                await session.execute(
                    select(Post, SocialAccount, User)
                    .join(SocialAccount, Post.social_account_id == SocialAccount.id)
                    .join(User, SocialAccount.user_id == User.id)
                    .where(Post.status == PostStatus.PUBLISHING, Post.claimed_at < deadline)
                    .with_for_update(of=Post, skip_locked=True)
                )
            ).all()
            updates = []
            for post, account, user in rows:
                await session.execute(
                    update(PublicationAttempt)
                    .where(
                        PublicationAttempt.post_id == post.id,
                        PublicationAttempt.claim_token == post.claim_token,
                        PublicationAttempt.finished_at.is_(None),
                    )
                    .values(
                        finished_at=now,
                        outcome=AttemptOutcome.UNKNOWN,
                        error_code=CLAIM_EXPIRED_CODE,
                        error_message=message,
                    )
                )
                post.status = PostStatus.UNKNOWN
                post.claim_token = None
                post.claimed_at = None
                post.last_error = message
                updates.append(_post_update(post, account, user, message))
                logger.warning("post %s: claim expired, status -> unknown", post.id)
        return updates

    def _sendable(self):
        """SQL condition: the post's channel and owner may still be used."""
        condition = SocialAccount.is_valid.is_(True)
        if self._config.allowed_owner_ids is not None:
            condition = condition & User.telegram_id.in_(self._config.allowed_owner_ids)
        return condition

    async def fail_unsendable(self, now: datetime) -> list[PostUpdate]:
        """Fail due posts whose channel was marked invalid (the bot lost its
        rights, or a rights check failed) or whose owner is no longer allowed.
        Nothing is sent; the operator can fix the channel and reschedule."""
        async with self._sessions() as session, session.begin():
            rows = (
                await session.execute(
                    select(Post, SocialAccount, User)
                    .join(SocialAccount, Post.social_account_id == SocialAccount.id)
                    .join(User, SocialAccount.user_id == User.id)
                    .where(
                        Post.status == PostStatus.SCHEDULED,
                        Post.next_attempt_at <= now,
                        ~self._sendable(),
                    )
                    .with_for_update(of=Post, skip_locked=True)
                )
            ).all()
            updates = []
            for post, account, user in rows:
                if account.is_valid:
                    code, message = OWNER_REMOVED_CODE, "The owner is no longer allowed to publish."
                else:
                    code = CHANNEL_INVALID_CODE
                    message = account.last_error or "The bot can no longer post to this channel."
                post.status = PostStatus.FAILED
                post.next_attempt_at = None
                post.last_error = message
                updates.append(_post_update(post, account, user, message))
                logger.warning("post %s: not sent (%s)", post.id, code)
        return updates

    # -- step 2 -------------------------------------------------------------
    async def claim_due(self, now: datetime, *, limit: int = 1) -> list[Claim]:
        async with self._sessions() as session, session.begin():
            rows = (
                await session.execute(
                    select(Post, SocialAccount.chat_id)
                    .join(SocialAccount, Post.social_account_id == SocialAccount.id)
                    .join(User, SocialAccount.user_id == User.id)
                    .where(
                        Post.status == PostStatus.SCHEDULED,
                        Post.next_attempt_at <= now,
                        self._sendable(),
                    )
                    .order_by(Post.next_attempt_at, Post.id)
                    .limit(limit)
                    .with_for_update(of=Post, skip_locked=True)
                )
            ).all()
            pending: list[tuple[Post, int, PublicationAttempt]] = []
            for post, chat_id in rows:
                token = uuid.uuid4()
                post.status = PostStatus.PUBLISHING
                post.claim_token = token
                post.claimed_at = now
                post.attempts += 1
                attempt = PublicationAttempt(
                    post_id=post.id, attempt_no=post.attempts, claim_token=token, started_at=now
                )
                session.add(attempt)
                pending.append((post, chat_id, attempt))
            await session.flush()
            return [
                Claim(
                    post_id=post.id,
                    attempt_id=attempt.id,
                    attempt_no=attempt.attempt_no,
                    token=attempt.claim_token,
                    chat_id=chat_id,
                    content=post.content,
                )
                for post, chat_id, attempt in pending
            ]

    # -- step 3 -------------------------------------------------------------
    async def _deliver(self, claim: Claim) -> DeliveryResult:
        if problem := validate_text(claim.content):
            return DeliveryResult(
                AttemptOutcome.REJECTED,
                error_code=problem,
                error_message="Text is empty or longer than Telegram allows; nothing was sent.",
            )
        try:
            message = await self._bot.send_message(
                chat_id=claim.chat_id,
                text=claim.content,
                parse_mode=None,  # publish the text exactly as written
                request_timeout=self._config.request_timeout,
            )
        except Exception as exc:
            result = classify_exception(exc)
            logger.warning(
                "post %s attempt %s: %s (%s)",
                claim.post_id,
                claim.attempt_no,
                result.outcome.value,
                result.error_code,
            )
            return result
        return DeliveryResult.sent(message.message_id)

    # -- step 4 -------------------------------------------------------------
    async def _finalize(self, claim: Claim, result: DeliveryResult) -> PostUpdate | None:
        now = self._clock()
        async with self._sessions() as session, session.begin():
            # Same lock order as expire_stale_claims: post first, then attempt.
            row = (
                await session.execute(
                    select(Post, SocialAccount, User)
                    .join(SocialAccount, Post.social_account_id == SocialAccount.id)
                    .join(User, SocialAccount.user_id == User.id)
                    .where(Post.id == claim.post_id)
                    .with_for_update(of=Post)
                )
            ).one_or_none()
            attempt = await session.get(PublicationAttempt, claim.attempt_id, with_for_update=True)
            if attempt is not None:
                attempt.finished_at = now
                attempt.outcome = result.outcome
                attempt.error_code = result.error_code
                attempt.error_message = result.error_message
                attempt.telegram_message_id = result.message_id
            if row is None:
                logger.warning(
                    "post %s was deleted while being published (outcome %s, message %s)",
                    claim.post_id,
                    result.outcome.value,
                    result.message_id,
                )
                return None
            post, account, user = row

            if post.status is not PostStatus.PUBLISHING or post.claim_token != claim.token:
                return await self._late_result(session, post, account, user, claim, result, now)

            post.claim_token = None
            post.claimed_at = None
            outcome = result.outcome
            if outcome is AttemptOutcome.SENT:
                post.status = PostStatus.PUBLISHED
                post.published_at = now
                post.telegram_message_id = result.message_id
                post.last_error = None
            elif outcome is AttemptOutcome.REJECTED:
                post.status = PostStatus.FAILED
                post.last_error = result.error_message
                if result.channel_lost:
                    account.is_valid = False
                    account.last_error = result.error_message
            elif outcome is AttemptOutcome.RETRY:
                if post.attempts >= self._config.max_attempts:
                    post.status = PostStatus.FAILED
                    post.last_error = (
                        f"Gave up after {post.attempts} attempts; last error: "
                        f"{result.error_message}"
                    )
                else:
                    post.status = PostStatus.SCHEDULED
                    post.next_attempt_at = now + self._backoff(post.attempts, result.retry_after)
                    post.last_error = result.error_message
            else:
                post.status = PostStatus.UNKNOWN
                post.last_error = result.error_message
            return _post_update(post, account, user, post.last_error)

    async def _late_result(
        self,
        session: AsyncSession,
        post: Post,
        account: SocialAccount,
        user: User,
        claim: Claim,
        result: DeliveryResult,
        now: datetime,
    ) -> PostUpdate | None:
        """Our claim expired before we got here, and the post moved on.

        Only a success matters: the message is in the channel. If no newer
        attempt has started and the post is waiting (`unknown`, or `scheduled`
        again by the operator), it becomes `published`, which also cancels a
        retry that would now be a known duplicate. Otherwise the post is left
        alone and the operator is told the channel may have two copies.
        Attempt ids only grow, so "newer attempt" does not depend on the
        `attempts` counter, which rescheduling resets."""
        if result.outcome is not AttemptOutcome.SENT:
            logger.warning(
                "post %s: late result %s ignored; post is %s",
                post.id,
                result.outcome.value,
                post.status.value,
            )
            return None
        latest = await session.scalar(
            select(func.max(PublicationAttempt.id)).where(PublicationAttempt.post_id == post.id)
        )
        if (
            latest == claim.attempt_id
            and post.status in (PostStatus.UNKNOWN, PostStatus.SCHEDULED)
            and post.claim_token is None
        ):
            post.status = PostStatus.PUBLISHED
            post.published_at = now
            post.next_attempt_at = None
            post.telegram_message_id = result.message_id
            post.last_error = None
            logger.info("post %s: late success, status -> published", post.id)
            return _post_update(post, account, user, None)
        if latest == claim.attempt_id and post.status is PostStatus.PUBLISHED:
            # The operator already said it is in the channel; now we know its id.
            post.telegram_message_id = post.telegram_message_id or result.message_id
            return None
        logger.warning(
            "post %s: late success (message %s) after the post moved on to %s",
            post.id,
            result.message_id,
            post.status.value,
        )
        return replace(_post_update(post, account, user, None), late_sent=True)

    def _backoff(self, attempts: int, retry_after: float | None) -> timedelta:
        exponential = self._config.retry_base * (2 ** max(attempts - 1, 0))
        delay = min(exponential, self._config.retry_max)
        if retry_after is not None:
            # Telegram's flood-control wait is a minimum, not a suggestion.
            delay = max(delay, timedelta(seconds=retry_after + 1))
        return delay

    async def _notify(self, upd: PostUpdate) -> None:
        if self._notifier is None:
            return
        try:
            await self._notifier(upd)
        except Exception:  # a notification must never break publishing
            logger.exception("could not notify about post %s", upd.post_id)


def _post_update(post: Post, account: SocialAccount, user: User, error: str | None) -> PostUpdate:
    return PostUpdate(
        post_id=post.id,
        status=post.status,
        owner_telegram_id=user.telegram_id,
        owner_language=user.language,
        topic=post.topic,
        channel_title=account.title,
        error=error,
    )
