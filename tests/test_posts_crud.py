"""Post operations: ownership scoping and state transitions (real PostgreSQL)."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from bot.models import Post, PostSource, PostStatus
from bot.services.crud import post as posts
from bot.services.crud import socials


async def test_create_post_validates_owner_and_content(sessions, factory):
    alice = await factory.user(1)
    bob = await factory.user(2)
    alice_channel = await factory.account(alice, chat_id=-1001)
    async with sessions() as s, s.begin():
        post = await posts.create_post(s, alice.id, account_id=alice_channel.id, content="Hi\nbody")
        assert post.status is PostStatus.DRAFT and post.topic == "Hi"
        assert post.source is PostSource.MANUAL
        with pytest.raises(posts.AccountUnavailableError):
            await posts.create_post(s, bob.id, account_id=alice_channel.id, content="x")
        with pytest.raises(posts.InvalidInputError, match="text_too_long"):
            await posts.create_post(s, alice.id, account_id=alice_channel.id, content="a" * 4097)
        with pytest.raises(posts.InvalidInputError, match="empty_text"):
            await posts.create_post(s, alice.id, account_id=alice_channel.id, content="  \n ")


async def test_other_users_posts_are_invisible(sessions, factory, clock):
    """IDOR: every operation is scoped by owner, not by the id in the callback."""
    alice = await factory.user(1)
    bob = await factory.user(2)
    post = await factory.post(await factory.account(alice, chat_id=-1001), "secret")
    async with sessions() as s, s.begin():
        assert await posts.list_posts(s, bob.id) == []
        for call in (
            posts.get_post(s, bob.id, post.id),
            posts.update_content(s, bob.id, post.id, "pwned"),
            posts.schedule_post(s, bob.id, post.id, when=clock(), now=clock()),
            posts.delete_post(s, bob.id, post.id),
        ):
            with pytest.raises(posts.PostNotFoundError):
                await call
    assert (await factory.get(Post, post.id)).content == "secret"


async def test_schedule_and_unschedule(sessions, factory, clock):
    user = await factory.user()
    post = await factory.post(await factory.account(user))
    when = clock() + timedelta(hours=2)
    async with sessions() as s, s.begin():
        scheduled = await posts.schedule_post(s, user.id, post.id, when=when, now=clock())
        assert scheduled.status is PostStatus.SCHEDULED
        assert scheduled.next_attempt_at == when == scheduled.scheduled_time
        back = await posts.unschedule_post(s, user.id, post.id)
        assert back.status is PostStatus.DRAFT and back.next_attempt_at is None


@pytest.mark.parametrize(
    ("delta", "code"), [(timedelta(minutes=-10), "in_past"), (timedelta(days=400), "too_far")]
)
async def test_schedule_time_limits(sessions, factory, clock, delta, code):
    user = await factory.user()
    post = await factory.post(await factory.account(user))
    async with sessions() as s, s.begin():
        with pytest.raises(posts.InvalidInputError, match=code):
            await posts.schedule_post(s, user.id, post.id, when=clock() + delta, now=clock())


@pytest.mark.parametrize(
    "status", [PostStatus.PUBLISHING, PostStatus.PUBLISHED, PostStatus.UNKNOWN]
)
async def test_posts_in_flight_or_done_cannot_be_edited(sessions, factory, clock, status):
    user = await factory.user()
    extra = {}
    if status is PostStatus.PUBLISHING:
        extra = {"claim_token": uuid.uuid4(), "claimed_at": clock()}
    post = await factory.post(await factory.account(user), "orig", status=status, **extra)
    async with sessions() as s, s.begin():
        with pytest.raises(posts.InvalidStateError) as info:
            await posts.update_content(s, user.id, post.id, "changed")
        assert info.value.status is status
    assert (await factory.get(Post, post.id)).content == "orig"


async def test_post_being_published_cannot_be_deleted(sessions, factory, clock):
    user = await factory.user()
    post = await factory.post(
        await factory.account(user),
        status=PostStatus.PUBLISHING,
        claim_token=uuid.uuid4(),
        claimed_at=clock(),
    )
    async with sessions() as s, s.begin():
        with pytest.raises(posts.InvalidStateError):
            await posts.delete_post(s, user.id, post.id)


async def test_reschedule_resets_attempts(sessions, factory, clock):
    user = await factory.user()
    post = await factory.post(await factory.account(user), status=PostStatus.FAILED, attempts=5)
    async with sessions() as s, s.begin():
        again = await posts.schedule_post(s, user.id, post.id, when=clock(), now=clock())
    assert again.status is PostStatus.SCHEDULED and again.attempts == 0


async def test_resolve_only_applies_to_unknown(sessions, factory, clock):
    user = await factory.user()
    post = await factory.post(await factory.account(user), status=PostStatus.DRAFT)
    async with sessions() as s, s.begin():
        with pytest.raises(posts.InvalidStateError):
            await posts.resolve_unknown(s, user.id, post.id, "published", now=clock())


async def test_deleting_a_channel_with_a_post_in_flight_is_refused(sessions, factory, clock):
    user = await factory.user()
    account = await factory.account(user)
    await factory.post(
        account, status=PostStatus.PUBLISHING, claim_token=uuid.uuid4(), claimed_at=clock()
    )
    async with sessions() as s, s.begin():
        with pytest.raises(socials.AccountBusyError):
            await socials.delete_account(s, user.id, account.id)


def test_topic_from_content():
    assert posts.topic_from_content("\n\n  Big   news \nbody") == "Big news"
    assert len(posts.topic_from_content("x" * 500)) == posts.TOPIC_MAX
