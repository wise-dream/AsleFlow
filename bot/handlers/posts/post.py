"""Post list, post card and the actions on it."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from aiogram import F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.handlers.common import EditPostStates, Routes, reply, show, user_tz
from bot.i18n import Translator
from bot.keyboards.callbacks import PostCb, ResolveCb, ScheduleCb
from bot.keyboards.menus import cancel_only
from bot.keyboards.posts import (
    PAGE_SIZE,
    confirm_delete,
    post_actions,
    posts_list,
    schedule_presets,
)
from bot.models import Post, User
from bot.services.crud import post as posts
from bot.services.schedule import format_local
from bot.views import post_card, posts_header

router = Routes("posts-view")


async def list_screen(
    session: AsyncSession, user: User, t: Translator, page: int
) -> tuple[str, object]:
    page = max(page, 0)
    items = await posts.list_posts(session, user.id, limit=PAGE_SIZE + 1, offset=page * PAGE_SIZE)
    counts = await posts.count_by_status(session, user.id)
    return posts_header(t, counts), posts_list(
        t, items[:PAGE_SIZE], page=page, has_more=len(items) > PAGE_SIZE
    )


async def card_screen(
    session: AsyncSession, user: User, t: Translator, settings: Settings, post: Post, page: int = 0
) -> tuple[str, object]:
    return post_card(t, post, user_tz(user, settings)), post_actions(t, post, page)


@router.message(Command("posts"))
async def posts_command(
    message: Message, state: FSMContext, session: AsyncSession, user: User, t: Translator
) -> None:
    await state.clear()
    text, markup = await list_screen(session, user, t, 0)
    await message.answer(text, reply_markup=markup)


@router.callback_query(PostCb.filter(F.action == "list"))
async def posts_page(
    callback: CallbackQuery, callback_data: PostCb, session: AsyncSession, user: User, t: Translator
) -> None:
    await callback.answer()
    text, markup = await list_screen(session, user, t, callback_data.page)
    await show(callback, text, markup)


async def _load(
    callback: CallbackQuery, session: AsyncSession, user: User, t: Translator, post_id: int
) -> Post | None:
    try:
        return await posts.get_post(session, user.id, post_id)
    except posts.PostNotFoundError:
        await callback.answer(t("posts.not_found"), show_alert=True)
        return None


async def _refresh(
    callback: CallbackQuery,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
    post: Post,
    page: int = 0,
) -> None:
    text, markup = await card_screen(session, user, t, settings, post, page)
    await show(callback, text, markup)


async def _state_error(callback: CallbackQuery, t: Translator, exc: posts.PostError) -> None:
    if isinstance(exc, posts.InvalidStateError):
        status = t(f"post.status.{exc.status.value}")
        await callback.answer(t("posts.invalid_state", status=status), show_alert=True)
    elif isinstance(exc, posts.PostNotFoundError):
        await callback.answer(t("posts.not_found"), show_alert=True)
    else:
        await callback.answer(t(f"posts.error.{exc.code}"), show_alert=True)


@router.callback_query(PostCb.filter(F.action == "view"))
async def view_post(
    callback: CallbackQuery,
    callback_data: PostCb,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
) -> None:
    post = await _load(callback, session, user, t, callback_data.id)
    if post is None:
        return
    await callback.answer()
    await _refresh(callback, session, user, t, settings, post, callback_data.page)


@router.callback_query(PostCb.filter(F.action == "schedule"))
async def schedule_menu(
    callback: CallbackQuery,
    callback_data: PostCb,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
) -> None:
    post = await _load(callback, session, user, t, callback_data.id)
    if post is None:
        return
    await callback.answer()
    tz = user_tz(user, settings)
    await show(callback, t("schedule.prompt", tz=tz.key), schedule_presets(t, post.id))


def preset_time(preset: str, now: datetime, user: User, settings: Settings) -> datetime | None:
    tz = user_tz(user, settings)
    if preset == "now":
        return now
    if preset == "1h":
        return now + timedelta(hours=1)
    if preset == "3h":
        return now + timedelta(hours=3)
    if preset == "tomorrow":
        local_tomorrow = now.astimezone(tz).date() + timedelta(days=1)
        return datetime.combine(local_tomorrow, time(9, 0), tzinfo=tz)
    return None


@router.callback_query(ScheduleCb.filter())
async def schedule_preset(
    callback: CallbackQuery,
    callback_data: ScheduleCb,
    state: FSMContext,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
    clock,
) -> None:
    if callback_data.preset == "custom":
        if await _load(callback, session, user, t, callback_data.id) is None:
            return
        await callback.answer()
        await state.set_state(EditPostStates.schedule_time)
        await state.update_data(post_id=callback_data.id)
        tz = user_tz(user, settings)
        await reply(callback, t("schedule.custom_prompt", tz=tz.key), cancel_only(t))
        return
    now = clock()
    when = preset_time(callback_data.preset, now, user, settings)
    if when is None:
        await callback.answer()
        return
    try:
        post = await posts.schedule_post(session, user.id, callback_data.id, when=when, now=now)
    except posts.PostError as exc:
        await _state_error(callback, t, exc)
        return
    tz = user_tz(user, settings)
    await callback.answer(
        t("schedule.done", when=format_local(post.next_attempt_at, tz), tz=tz.key)
    )
    await _refresh(callback, session, user, t, settings, post)


@router.callback_query(PostCb.filter(F.action.in_({"unschedule", "draft"})))
async def back_to_draft(
    callback: CallbackQuery,
    callback_data: PostCb,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
) -> None:
    action = posts.unschedule_post if callback_data.action == "unschedule" else posts.to_draft
    try:
        post = await action(session, user.id, callback_data.id)
    except posts.PostError as exc:
        await _state_error(callback, t, exc)
        return
    await callback.answer(t("posts.moved_to_draft"))
    await _refresh(callback, session, user, t, settings, post, callback_data.page)


@router.callback_query(ResolveCb.filter(F.action.in_({"published", "retry", "draft"})))
async def resolve(
    callback: CallbackQuery,
    callback_data: ResolveCb,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
    clock,
) -> None:
    try:
        post = await posts.resolve_unknown(
            session, user.id, callback_data.id, callback_data.action, now=clock()
        )
    except posts.PostError as exc:
        await _state_error(callback, t, exc)
        return
    await callback.answer(t(f"posts.resolved.{callback_data.action}"))
    await _refresh(callback, session, user, t, settings, post)


@router.callback_query(PostCb.filter(F.action == "delete"))
async def ask_delete(
    callback: CallbackQuery, callback_data: PostCb, session: AsyncSession, user: User, t: Translator
) -> None:
    post = await _load(callback, session, user, t, callback_data.id)
    if post is None:
        return
    await callback.answer()
    key = (
        "posts.delete_confirm_published"
        if post.status.value == "published"
        else "posts.delete_confirm"
    )
    await show(callback, t(key, id=post.id), confirm_delete(t, post.id, callback_data.page))


@router.callback_query(PostCb.filter(F.action == "delete_yes"))
async def do_delete(
    callback: CallbackQuery, callback_data: PostCb, session: AsyncSession, user: User, t: Translator
) -> None:
    try:
        await posts.delete_post(session, user.id, callback_data.id)
    except posts.PostError as exc:
        await _state_error(callback, t, exc)
        return
    await callback.answer(t("posts.deleted"))
    text, markup = await list_screen(session, user, t, callback_data.page)
    await show(callback, text, markup)
