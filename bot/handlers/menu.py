"""Main-menu buttons and cancel. Included first, so a menu button works in any
dialog state and a dialog can never swallow it as input. Buttons are matched
by their exact text in any locale (the prototype matched substrings such as
"post", so typing a post that mentioned "accounts" opened the accounts screen).
"""

from __future__ import annotations

from aiogram import F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.handlers.basic.settings import settings_text
from bot.handlers.common import Routes
from bot.handlers.posts.add import start_wizard
from bot.handlers.posts.post import list_screen
from bot.handlers.socials.social import accounts_text
from bot.i18n import Translator, button_variants
from bot.keyboards.menus import main_menu, settings_menu
from bot.models import User

router = Routes("menu")


@router.message(Command("cancel"))
@router.message(F.text.in_(button_variants("common.cancel")))
async def cancel(message: Message, state: FSMContext, t: Translator) -> None:
    await state.clear()
    await message.answer(t("common.cancelled"), reply_markup=main_menu(t))


@router.message(F.text.in_(button_variants("menu.posts")))
async def menu_posts(
    message: Message, state: FSMContext, session: AsyncSession, user: User, t: Translator
) -> None:
    await state.clear()
    text, markup = await list_screen(session, user, t, 0)
    await message.answer(text, reply_markup=markup)


@router.message(F.text.in_(button_variants("menu.new_post")))
async def menu_new_post(
    message: Message, state: FSMContext, session: AsyncSession, user: User, t: Translator
) -> None:
    text, markup = await start_wizard(session, state, user, t)
    await message.answer(text, reply_markup=markup)


@router.message(F.text.in_(button_variants("menu.accounts")))
async def menu_accounts(
    message: Message, state: FSMContext, session: AsyncSession, user: User, t: Translator
) -> None:
    await state.clear()
    text, markup = await accounts_text(session, user, t)
    await message.answer(text, reply_markup=markup)


@router.message(F.text.in_(button_variants("menu.settings")))
async def menu_settings(
    message: Message, state: FSMContext, user: User, t: Translator, settings: Settings
) -> None:
    await state.clear()
    await message.answer(settings_text(t, user, settings), reply_markup=settings_menu(t))
