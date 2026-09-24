"""Delivery semantics of the publisher, against real PostgreSQL and a fake
Telegram HTTP API (aiogram's real HTTP client and error mapping)."""

from __future__ import annotations

import asyncio
import socket
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from bot.models import AttemptOutcome, Post, PostStatus, PublicationAttempt, SocialAccount
from bot.services.crud import post as posts
from bot.services.crud.socials import AccountBusyError, delete_account
from bot.services.publishing import PostUpdate, Publisher, PublisherConfig
from tests.fake_telegram import Delay, Error, FakeTelegram

CHAT = -100123


def make_publisher(
    fake: FakeTelegram, sessions, clock, *, notes: list | None = None, timeout: float = 5, **cfg
) -> Publisher:
    async def notifier(update: PostUpdate) -> None:
        if notes is not None:
            notes.append(update)

    config = PublisherConfig(request_timeout=int(timeout) or 1, **cfg)
    return Publisher(fake.bot(timeout=timeout), sessions, config, clock=clock, notifier=notifier)


async def attempts_of(sessions, post_id: int) -> list[PublicationAttempt]:
    async with sessions() as s:
        result = await s.scalars(
            select(PublicationAttempt)
            .where(PublicationAttempt.post_id == post_id)
            .order_by(PublicationAttempt.id)
        )
        return list(result)


async def test_due_post_is_published_once_and_recorded(fake_tg, sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(
        account, "Release 1.2 is out", status=PostStatus.SCHEDULED, due=clock()
    )
    notes: list[PostUpdate] = []
    publisher = make_publisher(fake_tg, sessions, clock, notes=notes)

    report = await publisher.run_cycle()
    again = await publisher.run_cycle()

    assert report.published == 1 and again.claimed == 0
    assert fake_tg.texts_to(CHAT) == ["Release 1.2 is out"]
    assert fake_tg.sent[0].parse_mode is None  # published as plain text
    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.PUBLISHED
    assert stored.telegram_message_id == fake_tg.sent[0].message_id
    assert stored.claim_token is None and stored.claimed_at is None
    [attempt] = await attempts_of(sessions, post.id)
    assert attempt.outcome is AttemptOutcome.SENT and attempt.finished_at is not None
    assert [n.status for n in notes] == [PostStatus.PUBLISHED]


async def test_future_and_draft_posts_are_not_sent(fake_tg, sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    await factory.post(
        account, "later", status=PostStatus.SCHEDULED, due=clock() + timedelta(minutes=5)
    )
    await factory.post(account, "draft")
    report = await make_publisher(fake_tg, sessions, clock).run_cycle()
    assert report.claimed == 0 and fake_tg.sent == []


async def test_concurrent_publishers_send_each_post_exactly_once(fake_tg, sessions, factory, clock):
    """The 2025 prototype shared one session between concurrent tasks and sent
    5 due posts 12 times in 3 cycles. Here 4 publishers race over 30 posts."""
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    for i in range(30):
        await factory.post(account, f"post {i}", status=PostStatus.SCHEDULED, due=clock())
    publishers = [make_publisher(fake_tg, sessions, clock, batch_size=30) for _ in range(4)]

    reports = await asyncio.gather(*(p.run_cycle() for p in publishers))

    texts = fake_tg.texts_to(CHAT)
    assert len(texts) == 30 and len(set(texts)) == 30
    assert sum(r.published for r in reports) == 30
    async with sessions() as s:
        statuses = set((await s.scalars(select(Post.status))).all())
        attempts = (await s.scalars(select(PublicationAttempt))).all()
    assert statuses == {PostStatus.PUBLISHED}
    assert len(attempts) == 30 and {a.outcome for a in attempts} == {AttemptOutcome.SENT}


async def test_flood_control_is_retried_after_telegrams_wait(fake_tg, sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    fake_tg.script("sendMessage", Error(429, "Too Many Requests: retry after 40", retry_after=40))
    publisher = make_publisher(fake_tg, sessions, clock, retry_base=timedelta(seconds=5))

    first = await publisher.run_cycle()
    stored = await factory.get(Post, post.id)
    assert first.retried == 1 and fake_tg.sent == []
    assert stored.status is PostStatus.SCHEDULED
    assert stored.next_attempt_at == clock() + timedelta(seconds=41)  # Telegram's wait wins

    clock.advance(seconds=30)
    assert (await publisher.run_cycle()).claimed == 0
    clock.advance(seconds=11)
    assert (await publisher.run_cycle()).published == 1
    assert fake_tg.texts_to(CHAT) == ["x"]
    outcomes = [a.outcome for a in await attempts_of(sessions, post.id)]
    assert outcomes == [AttemptOutcome.RETRY, AttemptOutcome.SENT]


async def test_retries_stop_after_max_attempts(fake_tg, sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    fake_tg.script("sendMessage", *[Error(429, "Too Many Requests", retry_after=1)] * 3)
    notes: list[PostUpdate] = []
    publisher = make_publisher(fake_tg, sessions, clock, notes=notes, max_attempts=3)

    for _ in range(3):
        await publisher.run_cycle()
        clock.advance(hours=1)

    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.FAILED and "Gave up after 3 attempts" in stored.last_error
    assert fake_tg.sent == []
    assert [n.status for n in notes] == [PostStatus.FAILED]


@pytest.mark.parametrize(
    ("status", "description", "channel_lost"),
    [
        (400, "Bad Request: chat not found", True),
        (403, "Forbidden: bot is not a member of the channel chat", True),
        (400, "Bad Request: message is too long", False),
    ],
)
async def test_rejection_fails_post_without_retry(
    fake_tg, sessions, factory, clock, status, description, channel_lost
):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    fake_tg.script("sendMessage", Error(status, description))
    publisher = make_publisher(fake_tg, sessions, clock)

    await publisher.run_cycle()
    clock.advance(hours=2)
    assert (await publisher.run_cycle()).claimed == 0

    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.FAILED and description in stored.last_error
    acc = await factory.get(SocialAccount, account.id)
    assert acc.is_valid is (not channel_lost)
    [attempt] = await attempts_of(sessions, post.id)
    assert attempt.outcome is AttemptOutcome.REJECTED


async def test_lost_answer_marks_unknown_and_is_never_resent(fake_tg, sessions, factory, clock):
    """The request reaches Telegram (the message is created) but the answer
    comes after the client timeout. The publisher must not guess."""
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "maybe", status=PostStatus.SCHEDULED, due=clock())
    fake_tg.script("sendMessage", Delay(2.5))
    notes: list[PostUpdate] = []
    publisher = make_publisher(fake_tg, sessions, clock, notes=notes, timeout=1)

    report = await publisher.run_cycle()
    for _ in range(3):
        clock.advance(hours=1)
        await publisher.run_cycle()

    assert report.unknown == 1
    assert fake_tg.texts_to(CHAT) == ["maybe"]  # it did go out, exactly once
    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.UNKNOWN and stored.telegram_message_id is None
    [attempt] = await attempts_of(sessions, post.id)
    assert attempt.outcome is AttemptOutcome.UNKNOWN and attempt.error_code == "timeout"
    assert [n.status for n in notes] == [PostStatus.UNKNOWN]


async def test_operator_decides_unknown_results(fake_tg, sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    seen = await factory.post(account, "seen", status=PostStatus.UNKNOWN)
    missing = await factory.post(account, "missing", status=PostStatus.UNKNOWN)

    async with sessions() as s, s.begin():
        await posts.resolve_unknown(s, user.id, seen.id, "published", now=clock())
        await posts.resolve_unknown(s, user.id, missing.id, "retry", now=clock())
    await make_publisher(fake_tg, sessions, clock).run_cycle()

    assert (await factory.get(Post, seen.id)).status is PostStatus.PUBLISHED
    assert (await factory.get(Post, missing.id)).status is PostStatus.PUBLISHED
    assert fake_tg.texts_to(CHAT) == ["missing"]  # the confirmed one is not re-sent


async def test_server_error_is_unknown(fake_tg, sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    fake_tg.script("sendMessage", Error(502, "Bad Gateway"))
    await make_publisher(fake_tg, sessions, clock).run_cycle()
    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.UNKNOWN
    [attempt] = await attempts_of(sessions, post.id)
    assert attempt.error_code == "server_error"


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_connection_refused_is_safe_to_retry(sessions, factory, clock):
    """No TCP connection means the request never left: retry, not unknown."""
    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.client.telegram import TelegramAPIServer

    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    api = TelegramAPIServer.from_base(f"http://127.0.0.1:{_closed_port()}")
    bot = Bot("1:offline", session=AiohttpSession(api=api, timeout=2))
    publisher = Publisher(bot, sessions, PublisherConfig(request_timeout=2), clock=clock)

    report = await publisher.run_cycle()
    await bot.session.close()

    assert report.retried == 1
    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.SCHEDULED and stored.next_attempt_at > clock()
    [attempt] = await attempts_of(sessions, post.id)
    assert attempt.outcome is AttemptOutcome.RETRY and attempt.error_code == "connect_failed"


async def test_text_over_limit_fails_without_a_request(fake_tg, sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    # 2100 emoji = 4200 UTF-16 code units: over Telegram's limit though len() is 2100.
    post = await factory.post(account, "🙂" * 2100, status=PostStatus.SCHEDULED, due=clock())
    await make_publisher(fake_tg, sessions, clock).run_cycle()
    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.FAILED
    assert fake_tg.methods("sendMessage") == []


async def test_stale_claim_becomes_unknown_not_resent(fake_tg, sessions, factory, clock):
    """A process died after claiming (maybe after sending)."""
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    crashed = make_publisher(fake_tg, sessions, clock)
    [claim] = await crashed.claim_due(clock())  # ...and the process dies here

    clock.advance(minutes=1)
    survivor = make_publisher(fake_tg, sessions, clock, claim_lease=timedelta(minutes=5))
    assert (await survivor.run_cycle()).expired == []  # lease still valid
    clock.advance(minutes=5)
    report = await survivor.run_cycle()

    assert report.expired == [post.id] and fake_tg.sent == []
    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.UNKNOWN
    [attempt] = await attempts_of(sessions, post.id)
    assert attempt.id == claim.attempt_id and attempt.error_code == "claim_expired"


async def test_late_success_resolves_unknown(fake_tg, sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    slow = make_publisher(fake_tg, sessions, clock)
    [claim] = await slow.claim_due(clock())
    clock.advance(minutes=10)
    await make_publisher(fake_tg, sessions, clock).expire_stale_claims(clock())
    assert (await factory.get(Post, post.id)).status is PostStatus.UNKNOWN

    result = await slow._deliver(claim)  # the slow send finally completes
    await slow._finalize(claim, result)

    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.PUBLISHED
    assert stored.telegram_message_id == fake_tg.sent[0].message_id


async def test_stale_result_cannot_overwrite_a_newer_attempt(fake_tg, sessions, factory, clock):
    """Fencing: after expiry the operator re-queued the post and another
    publisher claimed it; the first publisher's late answer must not win."""
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    first = make_publisher(fake_tg, sessions, clock)
    [old_claim] = await first.claim_due(clock())
    clock.advance(minutes=10)
    second = make_publisher(fake_tg, sessions, clock)
    await second.expire_stale_claims(clock())
    async with sessions() as s, s.begin():
        await posts.resolve_unknown(s, user.id, post.id, "retry", now=clock())
    [new_claim] = await second.claim_due(clock())

    from bot.services.publishing import DeliveryResult

    late = DeliveryResult(AttemptOutcome.REJECTED, error_code="bad_request", error_message="old")
    assert await first._finalize(old_claim, late) is None

    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.PUBLISHING and stored.claim_token == new_claim.token


async def test_notifier_failure_does_not_break_publishing(fake_tg, sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())

    async def broken(_: PostUpdate) -> None:
        raise RuntimeError("notification channel down")

    publisher = Publisher(fake_tg.bot(), sessions, PublisherConfig(), clock=clock, notifier=broken)
    assert (await publisher.run_cycle()).published == 1
    assert (await factory.get(Post, post.id)).status is PostStatus.PUBLISHED


async def test_late_success_after_requeue_cancels_the_known_duplicate(
    fake_tg, sessions, factory, clock
):
    """The claim expired, the operator chose "send again", and only then did the
    first send turn out to have worked: the queued retry would be a duplicate."""
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    slow = make_publisher(fake_tg, sessions, clock)
    [claim] = await slow.claim_due(clock())
    clock.advance(minutes=10)
    await make_publisher(fake_tg, sessions, clock).expire_stale_claims(clock())
    async with sessions() as s, s.begin():
        await posts.resolve_unknown(s, user.id, post.id, "retry", now=clock())

    await slow._finalize(claim, await slow._deliver(claim))
    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.PUBLISHED

    await make_publisher(fake_tg, sessions, clock).run_cycle()
    assert len(fake_tg.sent) == 1


async def test_late_success_after_a_newer_attempt_warns_instead_of_resolving(
    fake_tg, sessions, factory, clock
):
    """Requeueing resets `attempts`, so the fence must compare attempt ids: here
    the newer attempt is also #1, and its own outcome is unknown."""
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    first = make_publisher(fake_tg, sessions, clock)
    [old_claim] = await first.claim_due(clock())
    clock.advance(minutes=10)
    second = make_publisher(fake_tg, sessions, clock, timeout=1)
    await second.expire_stale_claims(clock())
    async with sessions() as s, s.begin():
        await posts.resolve_unknown(s, user.id, post.id, "retry", now=clock())
    fake_tg.script("sendMessage", Delay(3))  # the newer attempt times out: unknown
    await second.run_cycle()
    assert (await factory.get(Post, post.id)).status is PostStatus.UNKNOWN

    warning = await first._finalize(old_claim, await first._deliver(old_claim))

    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.UNKNOWN  # still the operator's call
    assert warning is not None and warning.late_sent


async def test_posts_for_an_invalid_channel_fail_without_a_request(
    fake_tg, sessions, factory, clock
):
    user = await factory.user()
    account = await factory.account(
        user, chat_id=CHAT, is_valid=False, last_error="The bot was removed from the channel."
    )
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    notes: list[PostUpdate] = []

    report = await make_publisher(fake_tg, sessions, clock, notes=notes).run_cycle()

    assert report.claimed == 0 and fake_tg.calls == []
    stored = await factory.get(Post, post.id)
    assert stored.status is PostStatus.FAILED
    assert stored.last_error == "The bot was removed from the channel."
    assert [n.status for n in notes] == [PostStatus.FAILED]


async def test_posts_of_a_removed_operator_are_not_sent(fake_tg, sessions, factory, clock):
    user = await factory.user(telegram_id=1001)
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    notes: list[PostUpdate] = []
    publisher = make_publisher(
        fake_tg, sessions, clock, notes=notes, allowed_owner_ids=frozenset({2002})
    )

    await publisher.run_cycle()

    assert fake_tg.calls == [] and notes == []  # not even a notification
    assert (await factory.get(Post, post.id)).status is PostStatus.FAILED


async def test_success_does_not_mark_an_invalidated_channel_valid(
    fake_tg, sessions, factory, clock
):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())
    publisher = make_publisher(fake_tg, sessions, clock)
    [claim] = await publisher.claim_due(clock())
    async with sessions() as s, s.begin():  # a rights check fails meanwhile
        (await s.get(SocialAccount, account.id)).is_valid = False

    await publisher._finalize(claim, await publisher._deliver(claim))

    assert (await factory.get(SocialAccount, account.id)).is_valid is False


async def test_cycle_stops_between_posts_and_reports_progress(fake_tg, sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    for i in range(3):
        await factory.post(account, f"post {i}", status=PostStatus.SCHEDULED, due=clock())
    beats: list[int] = []
    publisher = make_publisher(fake_tg, sessions, clock)

    report = await publisher.run_cycle(
        stopping=lambda: len(beats) >= 2, progress=lambda: beats.append(1)
    )

    assert report.published == 2 and len(fake_tg.sent) == 2


async def test_deleting_a_post_waits_for_a_claim_in_progress(fake_tg, sessions, factory, clock):
    """The publisher's claim transaction holds the row; the delete must wait and
    then see `publishing`, not delete the row the publisher is about to send."""
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())

    async def delete() -> None:
        async with sessions() as s, s.begin():
            await posts.delete_post(s, user.id, post.id)

    async with sessions() as claimer, claimer.begin():
        claimed = await claimer.get(Post, post.id, with_for_update=True)
        claimed.status, claimed.claim_token, claimed.claimed_at = (
            PostStatus.PUBLISHING,
            uuid.uuid4(),
            clock(),
        )
        await claimer.flush()
        task = asyncio.create_task(delete())
        await asyncio.sleep(0.3)
        assert not task.done()  # blocked on the claim's row lock
    with pytest.raises(posts.InvalidStateError):
        await task
    assert (await factory.get(Post, post.id)) is not None


async def test_deleting_a_channel_waits_for_a_claim_in_progress(fake_tg, sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user, chat_id=CHAT)
    post = await factory.post(account, "x", status=PostStatus.SCHEDULED, due=clock())

    async def delete() -> None:
        async with sessions() as s, s.begin():
            await delete_account(s, user.id, account.id)

    async with sessions() as claimer, claimer.begin():
        claimed = await claimer.get(Post, post.id, with_for_update=True)
        claimed.status, claimed.claim_token, claimed.claimed_at = (
            PostStatus.PUBLISHING,
            uuid.uuid4(),
            clock(),
        )
        await claimer.flush()
        task = asyncio.create_task(delete())
        await asyncio.sleep(0.3)
        assert not task.done()
    with pytest.raises(AccountBusyError):
        await task
    assert (await factory.get(SocialAccount, account.id)) is not None
