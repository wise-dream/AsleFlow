from __future__ import annotations

from aiogram import F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.handlers.common import Routes, SettingsStates, show, user_tz
from bot.i18n import Translator
from bot.keyboards.callbacks import SettingsCb
from bot.keyboards.menus import cancel_only, language_picker, main_menu, settings_menu
from bot.models import User
from bot.services.crud.user import set_timezone
from bot.services.schedule import is_valid_timezone
from bot.views import preview

router = Routes("settings")


def settings_text(t: Translator, user: User, settings: Settings) -> str:
    return t(
        "settings.title",
        language=t("settings.language_name"),
        timezone=user_tz(user, settings).key,
    )


@router.message(Command("settings"))
async def settings_command(
    message: Message, state: FSMContext, user: User, t: Translator, settings: Settings
) -> None:
    await state.clear()
    await message.answer(settings_text(t, user, settings), reply_markup=settings_menu(t))


@router.callback_query(SettingsCb.filter(F.action == "language"))
async def pick_language(callback: CallbackQuery, t: Translator) -> None:
    await callback.answer()
    await show(callback, t("settings.choose_language"), language_picker())


@router.callback_query(SettingsCb.filter(F.action == "timezone"))
async def ask_timezone(callback: CallbackQuery, state: FSMContext, t: Translator) -> None:
    await callback.answer()
    await state.set_state(SettingsStates.timezone)
    await callback.bot.send_message(  # type: ignore[union-attr]
        callback.from_user.id, t("settings.timezone_prompt"), reply_markup=cancel_only(t)
    )


@router.message(SettingsStates.timezone, F.text)
async def save_timezone(
    message: Message, state: FSMContext, session: AsyncSession, user: User, t: Translator
) -> None:
    name = (message.text or "").strip()
    if not is_valid_timezone(name):
        await message.answer(t("settings.timezone_invalid", value=preview(name, 64)))
        return
    await set_timezone(session, user, name)
    await state.clear()
    await message.answer(t("settings.timezone_set", timezone=name), reply_markup=main_menu(t))
