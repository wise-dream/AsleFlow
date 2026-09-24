from __future__ import annotations

from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.handlers.common import AccountStates, Routes, reply, show, user_tz
from bot.i18n import Translator
from bot.keyboards.accounts import account_actions, confirm_delete
from bot.keyboards.callbacks import AccountCb
from bot.keyboards.menus import cancel_only, main_menu
from bot.models import Post, User
from bot.services.channels import ChannelCheckError, verify_channel
from bot.services.crud.socials import (
    AccountBusyError,
    delete_account,
    get_account,
    record_check,
    rename_account,
)
from bot.views import account_card

router = Routes("accounts-edit")


async def _missing(callback: CallbackQuery, t: Translator) -> None:
    await callback.answer(t("accounts.not_found"), show_alert=True)


@router.callback_query(AccountCb.filter(F.action == "view"))
async def view_account(
    callback: CallbackQuery,
    callback_data: AccountCb,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
) -> None:
    account = await get_account(session, user.id, callback_data.id)
    if account is None:
        await _missing(callback, t)
        return
    await callback.answer()
    await show(
        callback, account_card(t, account, user_tz(user, settings)), account_actions(t, account.id)
    )


@router.callback_query(AccountCb.filter(F.action == "check"))
async def check_account(
    callback: CallbackQuery,
    callback_data: AccountCb,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
    clock,
) -> None:
    account = await get_account(session, user.id, callback_data.id)
    if account is None:
        await _missing(callback, t)
        return
    try:
        info = await verify_channel(callback.bot, account.chat_id, user.telegram_id)  # type: ignore[arg-type]
    except ChannelCheckError as exc:
        if exc.code not in ChannelCheckError.INCONCLUSIVE:
            await record_check(
                session,
                account,
                ok=False,
                error=t(f"accounts.check.{exc.code}"),
                checked_at=clock(),
            )
        await callback.answer(t(f"accounts.check.{exc.code}"), show_alert=True)
    else:
        account.username = info.username
        await record_check(session, account, ok=True, error=None, checked_at=clock())
        await callback.answer(t("accounts.check.ok"), show_alert=True)
    await show(
        callback, account_card(t, account, user_tz(user, settings)), account_actions(t, account.id)
    )


@router.callback_query(AccountCb.filter(F.action == "rename"))
async def ask_rename(
    callback: CallbackQuery,
    callback_data: AccountCb,
    state: FSMContext,
    session: AsyncSession,
    user: User,
    t: Translator,
) -> None:
    if await get_account(session, user.id, callback_data.id) is None:
        await _missing(callback, t)
        return
    await callback.answer()
    await state.set_state(AccountStates.renaming)
    await state.update_data(account_id=callback_data.id)
    await reply(callback, t("accounts.rename_prompt"), cancel_only(t))


@router.message(AccountStates.renaming, F.text)
async def do_rename(
    message: Message, state: FSMContext, session: AsyncSession, user: User, t: Translator
) -> None:
    title = " ".join((message.text or "").split())
    if len(title) < 2:
        await message.answer(t("accounts.rename_too_short"))
        return
    data = await state.get_data()
    await state.clear()
    account = await rename_account(session, user.id, int(data.get("account_id", 0)), title)
    if account is None:
        await message.answer(t("accounts.not_found"), reply_markup=main_menu(t))
        return
    await message.answer(t("accounts.renamed", title=account.title), reply_markup=main_menu(t))


@router.callback_query(AccountCb.filter(F.action == "delete"))
async def ask_delete(
    callback: CallbackQuery,
    callback_data: AccountCb,
    session: AsyncSession,
    user: User,
    t: Translator,
) -> None:
    account = await get_account(session, user.id, callback_data.id)
    if account is None:
        await _missing(callback, t)
        return
    posts = await session.scalar(
        select(func.count(Post.id)).where(Post.social_account_id == account.id)
    )
    await callback.answer()
    await show(
        callback,
        t("accounts.delete_confirm", title=account.title, posts=posts or 0),
        confirm_delete(t, account.id),
    )


@router.callback_query(AccountCb.filter(F.action == "delete_yes"))
async def do_delete(
    callback: CallbackQuery,
    callback_data: AccountCb,
    session: AsyncSession,
    user: User,
    t: Translator,
) -> None:
    try:
        deleted = await delete_account(session, user.id, callback_data.id)
    except AccountBusyError:
        await callback.answer(t("accounts.delete_busy"), show_alert=True)
        return
    if not deleted:
        await _missing(callback, t)
        return
    await callback.answer()
    await show(callback, t("accounts.deleted"))
