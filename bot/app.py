"""Wiring: builds the dispatcher, the publisher and their dependencies."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import BaseStorage
from aiogram.types import BotCommand, BotCommandScopeDefault
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from bot.config import Settings
from bot.handlers import build_router
from bot.i18n import Translator
from bot.middlewares import (
    AccessMiddleware,
    DatabaseSessionMiddleware,
    I18nMiddleware,
    UpdateLoggingMiddleware,
    UserMiddleware,
)
from bot.notifications import make_notifier
from bot.services.ai import OpenAIService
from bot.services.publishing import Publisher, PublisherConfig, PublisherRunner
from bot.services.publishing.publisher import utcnow

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent

COMMANDS = ("posts", "new", "accounts", "settings", "about", "ai_status", "help", "cancel")


class SchemaNotReadyError(RuntimeError):
    pass


def create_bot(settings: Settings) -> Bot:
    return Bot(
        token=settings.bot_token.get_secret_value(),
        session=AiohttpSession(timeout=settings.telegram_request_timeout_seconds),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )


def create_ai(settings: Settings) -> OpenAIService:
    key = settings.openai_api_key
    return OpenAIService(
        api_key=key.get_secret_value() if key else None,
        model=settings.openai_model,
        base_url=settings.openai_base_url,
        timeout_seconds=settings.openai_timeout_seconds,
        max_output_tokens=settings.openai_max_output_tokens,
        temperature=settings.openai_temperature,
    )


def build_dispatcher(
    *,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    storage: BaseStorage,
    ai: OpenAIService,
    clock: Callable[[], datetime] = utcnow,
) -> Dispatcher:
    dp = Dispatcher(storage=storage, settings=settings, ai=ai, clock=clock)
    dp.update.middleware(UpdateLoggingMiddleware())
    dp.update.middleware(AccessMiddleware(settings.allowed_user_ids))
    dp.update.middleware(DatabaseSessionMiddleware(sessions))
    dp.update.middleware(UserMiddleware())
    dp.update.middleware(I18nMiddleware(settings.default_locale))
    dp.include_router(build_router())
    return dp


def build_publisher(
    bot: Bot,
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    clock: Callable[[], datetime] = utcnow,
) -> Publisher:
    config = PublisherConfig(
        batch_size=settings.publish_batch_size,
        max_attempts=settings.publish_max_attempts,
        claim_lease=timedelta(seconds=settings.publish_claim_lease_seconds),
        retry_base=timedelta(seconds=settings.publish_retry_base_seconds),
        retry_max=timedelta(seconds=settings.publish_retry_max_seconds),
        request_timeout=settings.telegram_request_timeout_seconds,
        allowed_owner_ids=settings.allowed_user_ids,
    )
    return Publisher(
        bot, sessions, config, clock=clock, notifier=make_notifier(bot, settings.default_locale)
    )


def build_runner(publisher: Publisher, settings: Settings) -> PublisherRunner:
    return PublisherRunner(
        publisher,
        interval_seconds=settings.publish_poll_seconds,
        heartbeat_path=settings.heartbeat_path,
    )


async def ensure_schema(engine: AsyncEngine) -> None:
    """Refuse to start against a database that is not at the code's migration head."""
    script = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))
    expected = set(script.get_heads())
    async with engine.connect() as conn:
        current = await conn.run_sync(
            lambda sync_conn: set(MigrationContext.configure(sync_conn).get_current_heads())
        )
    if current != expected:
        raise SchemaNotReadyError(
            f"database schema is at {sorted(current) or 'no revision'}, the code expects "
            f"{sorted(expected)}; run `alembic upgrade head`"
        )


async def set_commands(bot: Bot) -> None:
    for locale in ("en", "ru"):
        t = Translator(locale)
        commands = [BotCommand(command=c, description=t(f"command.{c}")) for c in COMMANDS]
        await bot.set_my_commands(
            commands,
            scope=BotCommandScopeDefault(),
            language_code=None if locale == "en" else locale,
        )
