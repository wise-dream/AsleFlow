from __future__ import annotations

from aiogram import F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.handlers.common import Routes, show
from bot.i18n import Translator
from bot.keyboards.accounts import accounts_list
from bot.keyboards.callbacks import AccountCb
from bot.models import User
from bot.services.crud.socials import list_accounts

router = Routes("accounts-list")


async def accounts_text(session: AsyncSession, user: User, t: Translator):
    accounts = await list_accounts(session, user.id)
    text = t("accounts.list") if accounts else t("accounts.none")
    return text, accounts_list(t, accounts)


@router.message(Command("accounts"))
async def accounts_command(
    message: Message, state: FSMContext, session: AsyncSession, user: User, t: Translator
) -> None:
    await state.clear()
    text, markup = await accounts_text(session, user, t)
    await message.answer(text, reply_markup=markup)


@router.callback_query(AccountCb.filter(F.action == "list"))
async def accounts_back(
    callback: CallbackQuery, session: AsyncSession, user: User, t: Translator
) -> None:
    await callback.answer()
    text, markup = await accounts_text(session, user, t)
    await show(callback, text, markup)
