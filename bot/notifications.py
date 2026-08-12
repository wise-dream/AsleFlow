"""Tells the post's owner what happened to it (published / failed / unknown)."""

from __future__ import annotations

from aiogram import Bot

from bot.i18n import translator_for
from bot.keyboards.posts import open_post, resolve_unknown
from bot.models import PostStatus
from bot.services.publishing import PostUpdate
from bot.views import preview


def make_notifier(bot: Bot, default_locale: str):
    async def notify(update: PostUpdate) -> None:
        t = translator_for(update.owner_language, default_locale)
        common = {"id": update.post_id, "topic": update.topic, "channel": update.channel_title}
        if update.status is PostStatus.PUBLISHED:
            text, markup = t("notify.published", **common), open_post(t, update.post_id)
        elif update.status is PostStatus.FAILED:
            text = t("notify.failed", error=preview(update.error or "?", 500), **common)
            markup = open_post(t, update.post_id)
        elif update.status is PostStatus.UNKNOWN:
            text = t("notify.unknown", error=preview(update.error or "?", 500), **common)
            markup = resolve_unknown(t, update.post_id)
        else:
            return
        await bot.send_message(update.owner_telegram_id, text, reply_markup=markup)

    return notify
