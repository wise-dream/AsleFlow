from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.i18n import Translator
from bot.keyboards.callbacks import NewPostCb, PostCb, ResolveCb, ScheduleCb
from bot.models import Post, PostStatus, SocialAccount
from bot.services.ai import Length, Style

STATUS_ICON = {
    PostStatus.DRAFT: "📝",
    PostStatus.SCHEDULED: "🗓",
    PostStatus.PUBLISHING: "⏳",
    PostStatus.PUBLISHED: "✅",
    PostStatus.FAILED: "❌",
    PostStatus.UNKNOWN: "⚠️",
}
PAGE_SIZE = 8


def _p(text: str, action: str, post_id: int = 0, page: int = 0) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=text, callback_data=PostCb(action=action, id=post_id, page=page).pack()
    )


def posts_list(
    t: Translator, posts: list[Post], *, page: int, has_more: bool
) -> InlineKeyboardMarkup:
    rows = [
        [_p(f"{STATUS_ICON[p.status]} #{p.id} · {p.topic[:40]}", "view", p.id, page)] for p in posts
    ]
    nav = []
    if page > 0:
        nav.append(_p(t("common.prev"), "list", page=page - 1))
    if has_more:
        nav.append(_p(t("common.next"), "list", page=page + 1))
    if nav:
        rows.append(nav)
    rows.append(
        [
            InlineKeyboardButton(
                text=t("posts.button.new"), callback_data=NewPostCb(action="start").pack()
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def post_actions(t: Translator, post: Post, page: int = 0) -> InlineKeyboardMarkup:
    pid = post.id
    rows: list[list[InlineKeyboardButton]] = []
    status = post.status
    if status is PostStatus.UNKNOWN:
        rows += [
            [_resolve(t("posts.button.resolve_published"), pid, "published")],
            [_resolve(t("posts.button.resolve_retry"), pid, "retry")],
            [_resolve(t("posts.button.resolve_draft"), pid, "draft")],
        ]
    if status in (PostStatus.DRAFT, PostStatus.FAILED):
        rows.append([_p(t("posts.button.schedule"), "schedule", pid, page)])
    if status is PostStatus.SCHEDULED:
        rows.append(
            [
                _p(t("posts.button.reschedule"), "schedule", pid, page),
                _p(t("posts.button.unschedule"), "unschedule", pid, page),
            ]
        )
    if status in (PostStatus.DRAFT, PostStatus.SCHEDULED, PostStatus.FAILED):
        rows.append(
            [
                _p(t("posts.button.edit_text"), "edit", pid, page),
                _p(t("posts.button.edit_topic"), "topic", pid, page),
            ]
        )
    if status is PostStatus.FAILED:
        rows.append([_p(t("posts.button.to_draft"), "draft", pid, page)])
    if status is PostStatus.PUBLISHING:
        rows.append([_p(t("posts.button.refresh"), "view", pid, page)])
    if status not in (PostStatus.PUBLISHING, PostStatus.UNKNOWN):
        rows.append([_p(t("posts.button.delete"), "delete", pid, page)])
    rows.append([_p(t("common.back"), "list", page=page)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _resolve(text: str, post_id: int, action: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=text, callback_data=ResolveCb(id=post_id, action=action).pack()
    )


def resolve_unknown(t: Translator, post_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_resolve(t("posts.button.resolve_published"), post_id, "published")],
            [_resolve(t("posts.button.resolve_retry"), post_id, "retry")],
            [_resolve(t("posts.button.resolve_draft"), post_id, "draft")],
        ]
    )


def open_post(t: Translator, post_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_p(t("posts.button.open"), "view", post_id)]])


def confirm_delete(t: Translator, post_id: int, page: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _p(t("common.yes_delete"), "delete_yes", post_id, page),
                _p(t("common.no"), "view", post_id, page),
            ]
        ]
    )


def schedule_presets(t: Translator, post_id: int) -> InlineKeyboardMarkup:
    def b(text: str, preset: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(
            text=text, callback_data=ScheduleCb(id=post_id, preset=preset).pack()
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [b(t("schedule.now"), "now")],
            [b(t("schedule.in_1h"), "1h"), b(t("schedule.in_3h"), "3h")],
            [b(t("schedule.tomorrow_9"), "tomorrow")],
            [b(t("schedule.custom"), "custom")],
            [_p(t("common.back"), "view", post_id)],
        ]
    )


def _np(text: str, action: str, value: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=text, callback_data=NewPostCb(action=action, value=value).pack()
    )


def choose_account(t: Translator, accounts: list[SocialAccount]) -> InlineKeyboardMarkup:
    rows = [[_np(acc.title, "account", str(acc.id))] for acc in accounts]
    rows.append([_np(t("common.cancel"), "cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def choose_method(t: Translator, *, ai_enabled: bool) -> InlineKeyboardMarkup:
    rows = [[_np(t("newpost.method.manual"), "manual")]]
    if ai_enabled:
        rows.append([_np(t("newpost.method.ai"), "ai")])
    rows.append([_np(t("common.cancel"), "cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def ai_options(t: Translator, *, style: str, length: str, language: str) -> InlineKeyboardMarkup:
    def pick(group: str, value: str, label: str, current: str) -> InlineKeyboardButton:
        return _np(("• " if value == current else "") + label, group, value)

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [pick("style", s.value, t(f"ai.style.{s.value}"), style) for s in Style],
            [pick("length", n.value, t(f"ai.length.{n.value}"), length) for n in Length],
            [
                pick("lang", "en", "English", language),
                pick("lang", "ru", "Русский", language),
            ],
            [_np(t("newpost.ai.generate"), "generate")],
            [_np(t("common.cancel"), "cancel")],
        ]
    )


def ai_preview(t: Translator, *, can_save: bool) -> InlineKeyboardMarkup:
    rows = []
    if can_save:
        rows.append([_np(t("newpost.ai.save"), "save")])
    rows.append([_np(t("newpost.ai.regenerate"), "generate")])
    rows.append([_np(t("newpost.ai.options"), "options")])
    rows.append([_np(t("common.cancel"), "cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
