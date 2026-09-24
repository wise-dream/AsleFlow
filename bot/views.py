"""Text of the bot's screens (pure functions, so they are easy to test)."""

from __future__ import annotations

import html
from collections import Counter
from zoneinfo import ZoneInfo

from bot.i18n import Raw, Translator
from bot.keyboards.posts import STATUS_ICON
from bot.models import Post, PostSource, PostStatus, SocialAccount
from bot.services.publishing import text_length
from bot.services.schedule import format_local

# Room left for the header of a post card inside one 4096-unit message.
PREVIEW_LIMIT = 3000


def preview(text: str, limit: int = PREVIEW_LIMIT) -> str:
    """Cut `text` to `limit` UTF-16 code units, the unit Telegram's message
    limit is counted in (an emoji outside the BMP takes two)."""
    if text_length(text) <= limit:
        return text
    budget, cut = limit - 1, 0
    for ch in text:
        width = 2 if ord(ch) > 0xFFFF else 1
        if budget < width:
            break
        budget -= width
        cut += 1
    return text[:cut] + "…"


def status_label(t: Translator, status: PostStatus) -> str:
    return f"{STATUS_ICON[status]} {t(f'post.status.{status.value}')}"


def post_card(t: Translator, post: Post, tz: ZoneInfo) -> str:
    lines = [
        t("posts.view.header", id=post.id, status=Raw(status_label(t, post.status))),
        t("posts.view.channel", title=post.social_account.title),
        t("posts.view.topic", topic=post.topic),
    ]
    if post.source is PostSource.AI:
        lines.append(t("posts.view.source_ai", model=post.ai_model or "?"))
    if post.status in (PostStatus.SCHEDULED, PostStatus.PUBLISHING):
        lines.append(
            t("posts.view.scheduled", when=format_local(post.next_attempt_at, tz), tz=tz.key)
        )
        if post.attempts:
            lines.append(t("posts.view.attempts", count=post.attempts))
    if post.status is PostStatus.PUBLISHED:
        lines.append(t("posts.view.published", when=format_local(post.published_at, tz), tz=tz.key))
    if post.status is PostStatus.UNKNOWN:
        lines.append(t("posts.view.unknown_help", channel=post.social_account.title))
    if post.last_error and post.status is not PostStatus.PUBLISHED:
        lines.append(t("posts.view.error", error=preview(post.last_error, 300)))
    lines.append(t("posts.view.length", length=text_length(post.content)))
    lines.append("")
    lines.append(Raw("<blockquote expandable>") + _esc(preview(post.content)) + "</blockquote>")
    return "\n".join(lines)


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def posts_header(t: Translator, counts: Counter[PostStatus]) -> str:
    if not counts:
        return t("posts.list.empty")
    parts = [f"{STATUS_ICON[s]} {counts[s]}" for s in PostStatus if counts.get(s)]
    return t("posts.list.title") + "\n" + Raw("  ".join(parts))


def account_card(t: Translator, account: SocialAccount, tz: ZoneInfo) -> str:
    lines = [
        t("accounts.view.title", title=account.title),
        t("accounts.view.chat_id", chat_id=account.chat_id),
    ]
    if account.username:
        lines.append(t("accounts.view.username", username=account.username))
    lines.append(t("accounts.view.ok") if account.is_valid else t("accounts.view.invalid"))
    if not account.is_valid and account.last_error:
        lines.append(t("posts.view.error", error=preview(account.last_error, 300)))
    lines.append(
        t("accounts.view.checked", when=format_local(account.rights_checked_at, tz), tz=tz.key)
    )
    return "\n".join(lines)
