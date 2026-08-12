from __future__ import annotations

from aiogram import F
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import SUPPORTED_LOCALES
from bot.handlers.common import Routes, reply, show
from bot.i18n import Translator
from bot.keyboards.callbacks import LangCb
from bot.keyboards.menus import language_picker, main_menu
from bot.models import User
from bot.services.crud.user import set_language

router = Routes("start")


@router.message(CommandStart())
async def start(message: Message, state: FSMContext, user: User, t: Translator) -> None:
    await state.clear()
    if user.language is None:
        await message.answer(
            t("start.choose_language", name=user.name), reply_markup=language_picker()
        )
        return
    await message.answer(t("start.welcome", name=user.name), reply_markup=main_menu(t))


@router.callback_query(LangCb.filter(F.code.in_(SUPPORTED_LOCALES)))
async def choose_language(
    callback: CallbackQuery, callback_data: LangCb, session: AsyncSession, user: User
) -> None:
    await set_language(session, user, callback_data.code)
    t = Translator(callback_data.code)
    await callback.answer()
    await show(callback, t("settings.language_set"))
    await reply(callback, t("start.welcome", name=user.name), main_menu(t))
