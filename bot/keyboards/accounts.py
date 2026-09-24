from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.i18n import Translator
from bot.keyboards.callbacks import AccountCb
from bot.models import SocialAccount


def _btn(text: str, action: str, account_id: int = 0) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=text, callback_data=AccountCb(action=action, id=account_id).pack()
    )


def accounts_list(t: Translator, accounts: list[SocialAccount]) -> InlineKeyboardMarkup:
    rows = [[_btn(("" if acc.is_valid else "⚠️ ") + acc.title, "view", acc.id)] for acc in accounts]
    rows.append([_btn(t("accounts.button.add"), "add")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def account_actions(t: Translator, account_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn(t("accounts.button.check"), "check", account_id)],
            [_btn(t("accounts.button.rename"), "rename", account_id)],
            [_btn(t("accounts.button.delete"), "delete", account_id)],
            [_btn(t("common.back"), "list")],
        ]
    )


def confirm_delete(t: Translator, account_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn(t("common.yes_delete"), "delete_yes", account_id),
                _btn(t("common.no"), "view", account_id),
            ]
        ]
    )
