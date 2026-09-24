from __future__ import annotations

import pytest
from pydantic import ValidationError

from bot.config import Settings

BASE = {
    "bot_token": "1:abc",
    "allowed_user_ids": "11, 22;33",
    "database_url": "postgresql+asyncpg://u:p@h/db",
}


def make(**overrides: object) -> Settings:
    return Settings(_env_file=None, **(BASE | overrides))  # type: ignore[arg-type]


def test_parses_ids_and_defaults():
    s = make()
    assert s.allowed_user_ids == frozenset({11, 22, 33})
    assert s.ai_enabled is False
    assert s.default_timezone == "UTC"


@pytest.mark.parametrize(
    "overrides",
    [
        {"allowed_user_ids": ""},  # an empty allowlist would open the bot to everyone
        {"database_url": "postgresql+psycopg2://u:p@h/db"},  # what the old setup.bash wrote
        {"default_timezone": "Mars/Olympus"},
        {"default_timezone": "Europe"},
        {"default_locale": "de"},
        {"publish_claim_lease_seconds": 50, "telegram_request_timeout_seconds": 30},
    ],
)
def test_rejects_bad_configuration(overrides):
    with pytest.raises(ValidationError):
        make(**overrides)


def test_blank_openai_key_means_ai_off():
    assert make(openai_api_key="  ").ai_enabled is False
    assert make(openai_api_key="sk-x").ai_enabled is True
