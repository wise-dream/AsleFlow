from __future__ import annotations

from aiogram.types import (
    ChatAdministratorRights,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    KeyboardButtonRequestChat,
    ReplyKeyboardMarkup,
)

from bot.i18n import Translator
from bot.keyboards.callbacks import LangCb, SettingsCb

CHANNEL_REQUEST_ID = 1


def main_menu(t: Translator) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=t("menu.new_post")), KeyboardButton(text=t("menu.posts"))],
            [KeyboardButton(text=t("menu.accounts")), KeyboardButton(text=t("menu.settings"))],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def language_picker() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🇬🇧 English", callback_data=LangCb(code="en").pack()),
                InlineKeyboardButton(text="🇷🇺 Русский", callback_data=LangCb(code="ru").pack()),
            ]
        ]
    )


def settings_menu(t: Translator) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("settings.language_button"),
                    callback_data=SettingsCb(action="language").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("settings.timezone_button"),
                    callback_data=SettingsCb(action="timezone").pack(),
                )
            ],
        ]
    )


def _rights(*, post: bool) -> ChatAdministratorRights:
    return ChatAdministratorRights(
        is_anonymous=False,
        can_manage_chat=False,
        can_delete_messages=False,
        can_manage_video_chats=False,
        can_restrict_members=False,
        can_promote_members=False,
        can_change_info=False,
        can_invite_users=False,
        can_post_stories=False,
        can_edit_stories=False,
        can_delete_stories=False,
        can_send_welcome_messages=False,
        can_post_messages=post,
    )


def channel_request(t: Translator) -> ReplyKeyboardMarkup:
    """Telegram's own channel picker: it lists only channels where the user may
    post, and asks to add the bot as an admin with posting rights if needed."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text=t("accounts.add.pick_button"),
                    request_chat=KeyboardButtonRequestChat(
                        request_id=CHANNEL_REQUEST_ID,
                        chat_is_channel=True,
                        user_administrator_rights=_rights(post=True),
                        bot_administrator_rights=_rights(post=True),
                        request_title=True,
                        request_username=True,
                    ),
                )
            ],
            [KeyboardButton(text=t("common.cancel"))],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def cancel_only(t: Translator) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t("common.cancel"))]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )
