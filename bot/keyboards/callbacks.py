"""Typed callback data. Telegram limits callback data to 64 bytes."""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData


class LangCb(CallbackData, prefix="lang"):
    code: str


class SettingsCb(CallbackData, prefix="set"):
    action: str  # language | timezone


class AccountCb(CallbackData, prefix="acc"):
    action: str  # list | add | view | check | rename | delete | delete_yes
    id: int = 0


class NewPostCb(CallbackData, prefix="np"):
    action: str  # account | manual | ai | style | length | lang | generate | save | cancel
    value: str = ""


class PostCb(CallbackData, prefix="p"):
    action: str  # list | view | edit | topic | schedule | unschedule | draft | delete | delete_yes
    id: int = 0
    page: int = 0


class ScheduleCb(CallbackData, prefix="sch"):
    id: int
    preset: str  # now | 1h | 3h | tomorrow | custom


class ResolveCb(CallbackData, prefix="rs"):
    id: int
    action: str  # published | retry | draft
