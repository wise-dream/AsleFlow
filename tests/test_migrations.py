"""The migrations are the only source of the schema: they must apply to an
empty database, round-trip, and match the models exactly."""

from __future__ import annotations

import asyncio

from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from tests.conftest import alembic_config, recreate_database, test_database_url


async def test_upgrade_downgrade_upgrade_and_no_drift():
    url = test_database_url("_migrations")
    await recreate_database(url)
    cfg = alembic_config(url)

    await asyncio.to_thread(command.upgrade, cfg, "head")
    await asyncio.to_thread(command.downgrade, cfg, "base")
    await asyncio.to_thread(command.upgrade, cfg, "head")
    # Raises if autogenerate would produce any operation (models != migrations).
    await asyncio.to_thread(command.check, cfg)

    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    finally:
        await engine.dispose()
    assert tables == {
        "alembic_version",
        "users",
        "social_accounts",
        "posts",
        "publication_attempts",
    }


def test_single_head():
    script = ScriptDirectory.from_config(alembic_config("postgresql+asyncpg://unused/x"))
    assert len(script.get_heads()) == 1


async def test_startup_refuses_unmigrated_database():
    import pytest

    from bot.app import SchemaNotReadyError, ensure_schema

    url = test_database_url("_empty")
    await recreate_database(url)
    engine = create_async_engine(url)
    try:
        with pytest.raises(SchemaNotReadyError):
            await ensure_schema(engine)
        await asyncio.to_thread(command.upgrade, alembic_config(url), "head")
        await ensure_schema(engine)  # no error once migrated
    finally:
        await engine.dispose()
