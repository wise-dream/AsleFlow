"""AsleFlow entry point: Telegram polling plus the background publisher."""

from __future__ import annotations

import asyncio
import logging
import sys

from aiogram.exceptions import TelegramUnauthorizedError
from aiogram.fsm.storage.redis import RedisStorage

from bot.app import (
    SchemaNotReadyError,
    build_dispatcher,
    build_publisher,
    build_runner,
    create_ai,
    create_bot,
    ensure_schema,
    set_commands,
)
from bot.config import get_settings
from db.connection import create_engine, create_session_factory, ping

logger = logging.getLogger("asleflow")


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    # aiogram logs every handled update at INFO; our middleware already does.
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)

    engine = create_engine(settings.database_url)
    await ping(engine)
    await ensure_schema(engine)
    logger.info("database reachable, schema at the migration head")
    sessions = create_session_factory(engine)

    storage = RedisStorage.from_url(
        settings.redis_url,
        state_ttl=settings.fsm_ttl_seconds,
        data_ttl=settings.fsm_ttl_seconds,
    )
    await storage.redis.ping()

    bot = create_bot(settings)
    ai = create_ai(settings)
    dp = build_dispatcher(settings=settings, sessions=sessions, storage=storage, ai=ai)
    runner = build_runner(build_publisher(bot, sessions, settings), settings)

    async def on_startup() -> None:
        me = await bot.get_me()
        logger.info(
            "bot @%s started; %d operator(s); AI %s",
            me.username,
            len(settings.allowed_user_ids),
            f"on ({ai.model})" if ai.enabled else "off",
        )
        await set_commands(bot)
        runner.start()

    async def on_shutdown() -> None:
        await runner.stop()

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await bot.session.close()
        await storage.close()
        await engine.dispose()


def main() -> None:
    try:
        asyncio.run(run())
    except SchemaNotReadyError as exc:
        logger.critical("%s", exc)
        sys.exit(2)
    except TelegramUnauthorizedError:
        logger.critical("Telegram rejected BOT_TOKEN; check the token from @BotFather")
        sys.exit(3)


if __name__ == "__main__":
    main()
