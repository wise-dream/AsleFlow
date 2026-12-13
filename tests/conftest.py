"""Test fixtures. Database tests run against a real PostgreSQL given by
TEST_DATABASE_URL; the schema is created by the Alembic migrations, not by
`create_all`, so every run also tests the migrations."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from alembic import command
from bot.models import Post, PostStatus, SocialAccount, User
from tests.fake_telegram import FakeTelegram

ROOT = Path(__file__).resolve().parent.parent
TABLES = ("publication_attempts", "posts", "social_accounts", "users")


def alembic_config(url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


async def recreate_database(url: str) -> None:
    target = make_url(url)
    admin = create_async_engine(target.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{target.database}" WITH (FORCE)'))
            await conn.execute(text(f'CREATE DATABASE "{target.database}"'))
    finally:
        await admin.dispose()


def test_database_url(suffix: str = "") -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.fail(
            "TEST_DATABASE_URL is not set. These tests need a real PostgreSQL; run\n"
            "  docker compose -f compose.test.yaml run --rm --build tests",
            pytrace=False,
        )
    if suffix:
        parsed = make_url(url)
        url = parsed.set(database=f"{parsed.database}{suffix}").render_as_string(
            hide_password=False
        )
    return url


test_database_url.__test__ = False  # type: ignore[attr-defined]


@pytest.fixture(scope="session")
async def database_url() -> AsyncIterator[str]:
    url = test_database_url()
    await recreate_database(url)
    await asyncio.to_thread(command.upgrade, alembic_config(url), "head")
    yield url


@pytest.fixture(scope="session")
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(database_url, pool_size=20, max_overflow=10)
    yield eng
    await eng.dispose()


@pytest.fixture
async def sessions(engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))


@pytest.fixture
async def fake_tg() -> AsyncIterator[FakeTelegram]:
    fake = FakeTelegram()
    await fake.start()
    yield fake
    await fake.close()


class Clock:
    """A controllable clock (aware UTC)."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2027, 3, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock() -> Clock:
    return Clock()


# -- data factories -----------------------------------------------------------
class Factory:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def user(self, telegram_id: int = 1001, **kw: object) -> User:
        async with self.sessions() as s, s.begin():
            user = User(telegram_id=telegram_id, name=f"user{telegram_id}", **kw)
            s.add(user)
        return user

    async def account(
        self, user: User, chat_id: int = -100123, title: str = "Test channel", **kw: object
    ) -> SocialAccount:
        async with self.sessions() as s, s.begin():
            acc = SocialAccount(user_id=user.id, chat_id=chat_id, title=title, **kw)
            s.add(acc)
        return acc

    async def post(
        self,
        account: SocialAccount,
        content: str = "Hello, channel!",
        *,
        status: PostStatus = PostStatus.DRAFT,
        due: datetime | None = None,
        **kw: object,
    ) -> Post:
        async with self.sessions() as s, s.begin():
            post = Post(
                social_account_id=account.id,
                topic=content.splitlines()[0][:50] or "topic",
                content=content,
                status=status,
                scheduled_time=due,
                next_attempt_at=due,
                **kw,
            )
            s.add(post)
        return post

    async def get(self, model: type, pk: int):
        async with self.sessions() as s:
            return await s.get(model, pk)


@pytest.fixture
def factory(sessions: async_sessionmaker[AsyncSession]) -> Factory:
    return Factory(sessions)
