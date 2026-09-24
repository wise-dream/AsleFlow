from __future__ import annotations

from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.handlers.common import Routes, user_tz
from bot.i18n import Translator
from bot.models import User
from bot.services.ai import OpenAIService
from bot.services.crud.post import count_by_status
from bot.services.crud.socials import list_accounts
from bot.views import posts_header

router = Routes("about")


@router.message(Command("about"))
async def about(
    message: Message,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
    ai: OpenAIService,
) -> None:
    accounts = await list_accounts(session, user.id)
    counts = await count_by_status(session, user.id)
    lines = [
        t("about.title", name=user.name),
        t("about.timezone", timezone=user_tz(user, settings).key),
        t("about.channels", count=len(accounts)),
        t("about.ai", model=ai.model) if ai.enabled else t("about.ai_off"),
        "",
        posts_header(t, counts),
    ]
    await message.answer("\n".join(lines))
