"""Channel rights are checked with Telegram, not taken from the client."""

from __future__ import annotations

import pytest

from bot.services.channels import ChannelCheckError, verify_channel
from tests.fake_telegram import BOT_ID

CHAT, OWNER = -100777, 501


async def check(fake, user_id=OWNER):
    return await verify_channel(fake.bot(), CHAT, user_id)


async def test_owner_with_posting_bot_passes(fake_tg):
    fake_tg.add_channel(CHAT, "News", "news_channel")
    fake_tg.set_member(CHAT, BOT_ID, "admin", can_post=True)
    fake_tg.set_member(CHAT, OWNER, "owner")
    info = await check(fake_tg)
    assert (info.chat_id, info.title, info.username) == (CHAT, "News", "news_channel")


async def test_admin_operator_with_post_right_passes(fake_tg):
    fake_tg.add_channel(CHAT, "News")
    fake_tg.set_member(CHAT, BOT_ID, "admin")
    fake_tg.set_member(CHAT, OWNER, "admin", can_post=True)
    assert (await check(fake_tg)).title == "News"


@pytest.mark.parametrize(
    ("bot_role", "bot_post", "user_role", "user_post", "code"),
    [
        ("member", True, "owner", True, "bot_not_admin"),
        ("admin", False, "owner", True, "bot_cannot_post"),
        ("admin", True, "member", True, "user_not_admin"),
        ("admin", True, "admin", False, "user_cannot_post"),
    ],
)
async def test_missing_rights_are_reported(fake_tg, bot_role, bot_post, user_role, user_post, code):
    fake_tg.add_channel(CHAT, "News")
    fake_tg.set_member(CHAT, BOT_ID, bot_role, can_post=bot_post)
    fake_tg.set_member(CHAT, OWNER, user_role, can_post=user_post)
    with pytest.raises(ChannelCheckError) as info:
        await check(fake_tg)
    assert info.value.code == code


async def test_unknown_chat(fake_tg):
    with pytest.raises(ChannelCheckError) as info:
        await check(fake_tg)
    assert info.value.code == "not_found"
