"""Connecting a channel.

Telegram's own chat picker (`request_chat`) lists only channels where the
operator may post and offers to add the bot with posting rights. The bot then
re-checks both sets of rights with getChatMember, because the client's
choice is not proof.
"""

from __future__ import annotations

from datetime import datetime

from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.handlers.common import AccountStates, Routes, reply
from bot.i18n import Translator
from bot.keyboards.callbacks import AccountCb
from bot.keyboards.menus import CHANNEL_REQUEST_ID, channel_request, main_menu
from bot.models import User
from bot.services.channels import ChannelCheckError, verify_channel
from bot.services.crud.socials import upsert_telegram_channel

router = Routes("accounts-add")


async def ask_for_channel(state: FSMContext, t: Translator) -> tuple[str, object]:
    await state.set_state(AccountStates.picking)
    return t("accounts.add.instruction"), channel_request(t)


@router.callback_query(AccountCb.filter(F.action == "add"))
async def add_account(callback: CallbackQuery, state: FSMContext, t: Translator) -> None:
    await callback.answer()
    text, markup = await ask_for_channel(state, t)
    await reply(callback, text, markup)


@router.message(F.chat_shared.request_id == CHANNEL_REQUEST_ID)
async def channel_shared(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User,
    t: Translator,
    clock,
) -> None:
    assert message.chat_shared is not None  # noqa: S101 - guaranteed by the filter
    assert message.bot is not None  # noqa: S101
    try:
        info = await verify_channel(message.bot, message.chat_shared.chat_id, user.telegram_id)
    except ChannelCheckError as exc:
        await message.answer(t(f"accounts.check.{exc.code}"), reply_markup=main_menu(t))
        await state.clear()
        return
    now: datetime = clock()
    account, created = await upsert_telegram_channel(
        session,
        user_id=user.id,
        chat_id=info.chat_id,
        title=info.title,
        username=info.username,
        checked_at=now,
    )
    await state.clear()
    key = "accounts.add.connected" if created else "accounts.add.refreshed"
    await message.answer(t(key, title=account.title), reply_markup=main_menu(t))
