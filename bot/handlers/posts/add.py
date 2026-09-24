"""New-post wizard: channel -> method -> (text | topic -> AI options -> draft) -> saved draft."""

from __future__ import annotations

import html
import logging

from aiogram import F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import Settings
from bot.handlers.common import NewPostStates, Routes, reply, show, user_tz
from bot.i18n import Translator
from bot.keyboards.accounts import accounts_list
from bot.keyboards.callbacks import NewPostCb
from bot.keyboards.menus import cancel_only, main_menu
from bot.keyboards.posts import ai_options, ai_preview, choose_account, choose_method, post_actions
from bot.models import PostSource, User
from bot.services.ai import AIError, Length, OpenAIService, PostRequest, Style
from bot.services.crud import post as posts
from bot.services.crud.socials import list_accounts
from bot.services.publishing import validate_text
from bot.views import post_card, preview

logger = logging.getLogger(__name__)
router = Routes("posts-add")


async def start_wizard(
    session: AsyncSession, state: FSMContext, user: User, t: Translator
) -> tuple[str, object]:
    await state.clear()
    accounts = [a for a in await list_accounts(session, user.id) if a.is_valid]
    if not accounts:
        return t("newpost.no_accounts"), accounts_list(t, [])
    return t("newpost.choose_account"), choose_account(t, accounts)


@router.message(Command("new"))
async def new_command(
    message: Message, state: FSMContext, session: AsyncSession, user: User, t: Translator
) -> None:
    text, markup = await start_wizard(session, state, user, t)
    await message.answer(text, reply_markup=markup)


@router.callback_query(NewPostCb.filter(F.action == "start"))
async def new_callback(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, user: User, t: Translator
) -> None:
    await callback.answer()
    text, markup = await start_wizard(session, state, user, t)
    await reply(callback, text, markup)


@router.callback_query(NewPostCb.filter(F.action == "cancel"))
async def cancel(callback: CallbackQuery, state: FSMContext, t: Translator) -> None:
    await state.clear()
    await callback.answer()
    await show(callback, t("newpost.cancelled"))


@router.callback_query(NewPostCb.filter(F.action == "account"))
async def pick_account(
    callback: CallbackQuery,
    callback_data: NewPostCb,
    state: FSMContext,
    session: AsyncSession,
    user: User,
    t: Translator,
    ai: OpenAIService,
) -> None:
    accounts = {a.id: a for a in await list_accounts(session, user.id) if a.is_valid}
    value = callback_data.value or ""
    account = accounts.get(int(value)) if value.isdigit() else None
    if account is None:
        await callback.answer(t("accounts.not_found"), show_alert=True)
        return
    await state.update_data(account_id=account.id)
    await callback.answer()
    await show(
        callback,
        t("newpost.choose_method", title=account.title)
        + ("" if ai.enabled else "\n\n" + t("newpost.ai_disabled")),
        choose_method(t, ai_enabled=ai.enabled),
    )


@router.callback_query(NewPostCb.filter(F.action == "manual"))
async def manual(callback: CallbackQuery, state: FSMContext, t: Translator) -> None:
    if "account_id" not in await state.get_data():  # a button from a finished dialog
        await callback.answer(t("newpost.expired"), show_alert=True)
        return
    await callback.answer()
    await state.set_state(NewPostStates.text)
    await reply(callback, t("newpost.manual.prompt"), cancel_only(t))


@router.message(NewPostStates.text, F.text)
async def manual_text(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
) -> None:
    data = await state.get_data()
    try:
        post = await posts.create_post(
            session, user.id, account_id=int(data.get("account_id", 0)), content=message.text or ""
        )
    except (posts.AccountUnavailableError, posts.ChannelInvalidError) as exc:
        await state.clear()  # retyping the text cannot fix this
        await message.answer(t(f"posts.error.{exc.code}"), reply_markup=main_menu(t))
        return
    except posts.PostError as exc:
        await message.answer(t(f"posts.error.{exc.code}"))
        return
    await state.clear()
    await message.answer(t("newpost.saved"), reply_markup=main_menu(t))
    await message.answer(
        post_card(t, post, user_tz(user, settings)), reply_markup=post_actions(t, post)
    )


@router.callback_query(NewPostCb.filter(F.action == "ai"))
async def ai_start(
    callback: CallbackQuery, state: FSMContext, t: Translator, ai: OpenAIService
) -> None:
    if not ai.enabled:
        await callback.answer(t("newpost.ai_disabled"), show_alert=True)
        return
    await callback.answer()
    await state.set_state(NewPostStates.topic)
    await reply(callback, t("newpost.ai.topic_prompt"), cancel_only(t))


@router.message(NewPostStates.topic, F.text)
async def ai_topic(message: Message, state: FSMContext, user: User, t: Translator) -> None:
    topic = " ".join((message.text or "").split())
    if len(topic) < 3:
        await message.answer(t("newpost.ai.topic_too_short"))
        return
    options = {
        "topic": topic[: posts.TOPIC_MAX],
        "style": Style.FRIENDLY.value,
        "length": Length.MEDIUM.value,
        "language": user.language or t.locale,
    }
    await state.update_data(**options)
    await state.set_state(NewPostStates.options)
    await message.answer(t("newpost.ai.preparing"), reply_markup=main_menu(t))
    await message.answer(
        t("newpost.ai.options_title", topic=options["topic"]),
        reply_markup=ai_options(
            t, style=options["style"], length=options["length"], language=options["language"]
        ),
    )


@router.callback_query(NewPostCb.filter(F.action.in_({"style", "length", "lang", "options"})))
async def ai_option(
    callback: CallbackQuery, callback_data: NewPostCb, state: FSMContext, t: Translator
) -> None:
    data = await state.get_data()
    if "topic" not in data:
        await callback.answer(t("newpost.expired"), show_alert=True)
        return
    allowed = {
        "style": {s.value for s in Style},
        "length": {n.value for n in Length},
        "lang": {"en", "ru"},
    }
    if callback_data.action in allowed and callback_data.value in allowed[callback_data.action]:
        field = "language" if callback_data.action == "lang" else callback_data.action
        data[field] = callback_data.value
        await state.update_data(**{field: callback_data.value})
    await state.set_state(NewPostStates.options)
    await callback.answer()
    await show(
        callback,
        t("newpost.ai.options_title", topic=data["topic"]),
        ai_options(t, style=data["style"], length=data["length"], language=data["language"]),
    )


# Operators with a generation in flight. One process serves all updates, so an
# in-memory set is enough to stop repeated taps from starting parallel LLM calls.
_generating: set[int] = set()


@router.callback_query(NewPostCb.filter(F.action == "generate"))
async def ai_generate(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    t: Translator,
    ai: OpenAIService,
) -> None:
    data = await state.get_data()
    if "topic" not in data:
        await callback.answer(t("newpost.expired"), show_alert=True)
        return
    operator = callback.from_user.id
    if operator in _generating:
        await callback.answer(t("newpost.ai.generating"))
        return
    _generating.add(operator)
    try:
        # Return the pooled connection before a call that can take minutes.
        await session.commit()
        await callback.answer()
        await show(callback, t("newpost.ai.generating"))
        request = PostRequest(
            topic=data["topic"],
            style=Style(data["style"]),
            length=Length(data["length"]),
            language=data["language"],
        )
        try:
            result = await ai.generate_post(request)
        except AIError as exc:
            logger.warning("AI drafting failed: %s", exc)
            await show(callback, t(f"ai.error.{exc.code}"), ai_preview(t, can_save=False))
            return
    finally:
        _generating.discard(operator)
    problem = validate_text(result.text)
    await state.update_data(draft=result.text, model=result.model)
    await state.set_state(NewPostStates.preview)
    notes = []
    if result.truncated:
        notes.append(t("newpost.ai.truncated"))
    if problem:
        notes.append(t(f"posts.error.{problem}"))
    text = t("newpost.ai.preview_title") + "\n\n" + _quote(preview(result.text))
    if notes:
        text += "\n\n" + "\n".join(notes)
    await show(callback, text, ai_preview(t, can_save=problem is None))


def _quote(text: str) -> str:
    return "<blockquote expandable>" + html.escape(text, quote=False) + "</blockquote>"


@router.callback_query(NewPostCb.filter(F.action == "save"))
async def ai_save(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    user: User,
    t: Translator,
    settings: Settings,
) -> None:
    data = await state.get_data()
    if "draft" not in data:
        await callback.answer(t("newpost.expired"), show_alert=True)
        return
    try:
        post = await posts.create_post(
            session,
            user.id,
            account_id=int(data.get("account_id", 0)),
            content=data["draft"],
            topic=data["topic"],
            source=PostSource.AI,
            ai_model=data.get("model"),
        )
    except posts.PostError as exc:
        await callback.answer(t(f"posts.error.{exc.code}"), show_alert=True)
        return
    await state.clear()
    await callback.answer(t("newpost.saved"))
    await show(callback, post_card(t, post, user_tz(user, settings)), post_actions(t, post))
