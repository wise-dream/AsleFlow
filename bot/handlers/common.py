"""Helpers shared by handlers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from zoneinfo import ZoneInfo

from aiogram import Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.config import Settings
from bot.models import User
from bot.services.schedule import zone


class Routes:
    """Collects handlers with router-style decorators and builds a fresh
    `Router` on demand. aiogram routers can be attached to one parent only, so
    module-level routers would make a second Dispatcher (tests) impossible."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._handlers: list[tuple[str, tuple[Any, ...], Callable[..., Any]]] = []

    def _add(self, observer: str, filters: tuple[Any, ...]) -> Callable[..., Any]:
        def decorator(handler: Callable[..., Any]) -> Callable[..., Any]:
            self._handlers.append((observer, filters, handler))
            return handler

        return decorator

    def message(self, *filters: Any) -> Callable[..., Any]:
        return self._add("message", filters)

    def callback_query(self, *filters: Any) -> Callable[..., Any]:
        return self._add("callback_query", filters)

    def build(self) -> Router:
        router = Router(name=self.name)
        for observer, filters, handler in self._handlers:
            getattr(router, observer).register(handler, *filters)
        return router


class NewPostStates(StatesGroup):
    text = State()
    topic = State()
    options = State()
    preview = State()


class EditPostStates(StatesGroup):
    content = State()
    topic = State()
    schedule_time = State()


class AccountStates(StatesGroup):
    picking = State()
    renaming = State()


class SettingsStates(StatesGroup):
    timezone = State()


def user_tz(user: User, settings: Settings) -> ZoneInfo:
    return zone(user.timezone, settings.default_timezone)


async def show(
    callback: CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None
) -> None:
    """Replace the callback's message, or send a new one if it cannot be edited."""
    message = callback.message
    if isinstance(message, Message):
        try:
            await message.edit_text(text, reply_markup=markup)
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc):
                return
    if callback.bot is not None and callback.from_user is not None:
        await callback.bot.send_message(callback.from_user.id, text, reply_markup=markup)


async def reply(callback: CallbackQuery, text: str, markup=None) -> None:
    """Send a new message in the callback's chat."""
    if callback.bot is not None and callback.from_user is not None:
        await callback.bot.send_message(callback.from_user.id, text, reply_markup=markup)
