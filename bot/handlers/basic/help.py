from __future__ import annotations

from aiogram.filters import Command
from aiogram.types import Message

from bot.handlers.common import Routes
from bot.i18n import Translator
from bot.keyboards.menus import main_menu
from bot.services.ai import OpenAIService

router = Routes("help")


@router.message(Command("help"))
async def help_command(message: Message, t: Translator) -> None:
    await message.answer(t("help"), reply_markup=main_menu(t))


@router.message(Command("ai_status"))
async def ai_status(message: Message, t: Translator, ai: OpenAIService) -> None:
    if not ai.enabled:
        await message.answer(t("ai.status.disabled"))
        return
    progress = await message.answer(t("ai.status.checking"))
    ok = await ai.check()
    await progress.edit_text(t("ai.status.ok" if ok else "ai.status.failed", model=ai.model))
