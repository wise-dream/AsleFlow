"""Editing text/topic and typing a custom publication time."""

from __future__ import annotations

from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.handlers.common import EditPostStates, Routes, reply, user_tz
from bot.i18n import Translator
from bot.keyboards.callbacks import PostCb
from bot.keyboards.menus import cancel_only, main_menu
from bot.keyboards.posts import post_actions
from bot.models import User
from bot.services.crud import post as posts
from bot.services.schedule import TimeFormatError, parse_publish_time
from bot.views import post_card

router = Routes("posts-edit")


@router.callback_query(PostCb.filter(F.action.in_({"edit", "topic"})))
async def ask_edit(
    callback: CallbackQuery,
    callback_data: PostCb,
    state: FSMContext,
    session: AsyncSession,
    user: User,
    t: Translator,
) -> None:
    try:
        post = await posts.get_post(session, user.id, callback_data.id)
    except posts.PostNotFoundError:
        await callback.answer(t("posts.not_found"), show_alert=True)
        return
    if post.status not in posts.EDITABLE:
        status = t(f"post.status.{post.status.value}")
        await callback.answer(t("posts.invalid_state", status=status), show_alert=True)
        return
    await callback.answer()
    editing_text = callback_data.action == "edit"
    await state.set_state(EditPostStates.content if editing_text else EditPostStates.topic)
    await state.update_data(post_id=post.id)
    prompt = t("posts.edit.text_prompt") if editing_text else t("posts.edit.topic_prompt")
    await reply(callback, prompt, cancel_only(t))
    if editing_text:
        # Send the current text as a plain message so it can be copied and edited.
        await callback.bot.send_message(  # type: ignore[union-attr]
            callback.from_user.id, post.content, parse_mode=None
        )


async def _finish(
    message: Message, state: FSMContext, user: User, t: Translator, settings: Settings, post
) -> None:
    await state.clear()
    await message.answer(t("posts.updated"), reply_markup=main_menu(t))
    await message.answer(
        post_card(t, post, user_tz(user, settings)), reply_markup=post_actions(t, post)
    )


@router.message(EditPostStates.content, F.text)
async def save_text(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
) -> None:
    post_id = int((await state.get_data()).get("post_id", 0))
    try:
        post = await posts.update_content(session, user.id, post_id, message.text or "")
    except posts.InvalidInputError as exc:
        await message.answer(t(f"posts.error.{exc.code}"))
        return
    except posts.PostError as exc:
        await state.clear()
        await message.answer(_error_text(t, exc), reply_markup=main_menu(t))
        return
    await _finish(message, state, user, t, settings, post)


@router.message(EditPostStates.topic, F.text)
async def save_topic(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
) -> None:
    post_id = int((await state.get_data()).get("post_id", 0))
    try:
        post = await posts.update_topic(session, user.id, post_id, message.text or "")
    except posts.InvalidInputError as exc:
        await message.answer(t(f"posts.error.{exc.code}"))
        return
    except posts.PostError as exc:
        await state.clear()
        await message.answer(_error_text(t, exc), reply_markup=main_menu(t))
        return
    await _finish(message, state, user, t, settings, post)


@router.message(EditPostStates.schedule_time, F.text)
async def save_time(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
    clock,
) -> None:
    post_id = int((await state.get_data()).get("post_id", 0))
    tz = user_tz(user, settings)
    now = clock()
    try:
        when = parse_publish_time(message.text or "", tz, now)
        post = await posts.schedule_post(session, user.id, post_id, when=when, now=now)
    except TimeFormatError:
        await message.answer(t("schedule.bad_format", tz=tz.key))
        return
    except posts.InvalidInputError as exc:
        await message.answer(t(f"posts.error.{exc.code}"))
        return
    except posts.PostError as exc:
        await state.clear()
        await message.answer(_error_text(t, exc), reply_markup=main_menu(t))
        return
    await _finish(message, state, user, t, settings, post)


def _error_text(t: Translator, exc: posts.PostError) -> str:
    if isinstance(exc, posts.InvalidStateError):
        return t("posts.invalid_state", status=t(f"post.status.{exc.status.value}"))
    if isinstance(exc, posts.PostNotFoundError):
        return t("posts.not_found")
    return t(f"posts.error.{exc.code}")
