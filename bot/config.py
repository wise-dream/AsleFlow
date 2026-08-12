"""Application settings, read from the environment (and `.env` for local runs).

Every setting is validated at startup so a misconfigured deployment fails fast
instead of half-working (the 2025 prototype read variables its setup script
never wrote).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

SUPPORTED_LOCALES = ("en", "ru")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Telegram -----------------------------------------------------------
    bot_token: SecretStr
    # Telegram user ids allowed to use the bot. The bot is private: an empty
    # list is rejected so a deployment never ends up open to everyone.
    allowed_user_ids: Annotated[frozenset[int], NoDecode]
    telegram_request_timeout_seconds: int = Field(default=30, ge=5, le=120)

    # --- Storage ------------------------------------------------------------
    database_url: str
    redis_url: str = "redis://localhost:6379/0"
    # How long an unfinished dialog (FSM state) survives in Redis.
    fsm_ttl_seconds: int = Field(default=86_400, ge=60)

    # --- Localisation -------------------------------------------------------
    default_locale: str = "en"
    default_timezone: str = "UTC"

    # --- LLM (optional; without a key AI drafting is switched off) ----------
    openai_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    openai_timeout_seconds: float = Field(default=60, gt=0, le=300)
    openai_max_output_tokens: int = Field(default=800, ge=64, le=8192)
    # Some models accept only the default temperature; leave unset for those.
    openai_temperature: float | None = Field(default=None, ge=0, le=2)

    # --- Publishing ---------------------------------------------------------
    publish_poll_seconds: float = Field(default=30, ge=1, le=3600)
    publish_batch_size: int = Field(default=10, ge=1, le=100)
    publish_max_attempts: int = Field(default=5, ge=1, le=20)
    # A post claimed for sending longer ago than this is treated as an
    # interrupted send and moved to `unknown` (never re-sent automatically).
    publish_claim_lease_seconds: int = Field(default=300, ge=30)
    publish_retry_base_seconds: int = Field(default=30, ge=1)
    publish_retry_max_seconds: int = Field(default=3600, ge=1)
    heartbeat_path: str | None = "/tmp/asleflow-heartbeat"  # noqa: S108 - container-local file

    log_level: str = "INFO"

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def _parse_ids(cls, value: object) -> object:
        if isinstance(value, str):
            parts = [p.strip() for p in value.replace(";", ",").split(",")]
            return frozenset(int(p) for p in parts if p)
        if isinstance(value, int):
            return frozenset({value})
        return value

    @field_validator("allowed_user_ids")
    @classmethod
    def _require_ids(cls, value: frozenset[int]) -> frozenset[int]:
        if not value:
            raise ValueError("ALLOWED_USER_IDS must list at least one Telegram user id")
        return value

    @field_validator("database_url")
    @classmethod
    def _async_driver(cls, value: str) -> str:
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use the asyncpg driver: postgresql+asyncpg://...")
        return value

    @field_validator("default_locale")
    @classmethod
    def _known_locale(cls, value: str) -> str:
        if value not in SUPPORTED_LOCALES:
            raise ValueError(f"DEFAULT_LOCALE must be one of {SUPPORTED_LOCALES}")
        return value

    @field_validator("default_timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Unknown DEFAULT_TIMEZONE: {value}") from exc
        return value

    @field_validator("openai_api_key")
    @classmethod
    def _blank_key_is_none(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().strip():
            return None
        return value

    @model_validator(mode="after")
    def _lease_outlives_request(self) -> Settings:
        # The lease must be longer than one Telegram request, otherwise a slow
        # but successful send could be declared "interrupted".
        if self.publish_claim_lease_seconds <= 2 * self.telegram_request_timeout_seconds:
            raise ValueError(
                "PUBLISH_CLAIM_LEASE_SECONDS must exceed 2 x TELEGRAM_REQUEST_TIMEOUT_SECONDS"
            )
        if self.publish_retry_max_seconds < self.publish_retry_base_seconds:
            raise ValueError("PUBLISH_RETRY_MAX_SECONDS must be >= PUBLISH_RETRY_BASE_SECONDS")
        return self

    @property
    def ai_enabled(self) -> bool:
        return self.openai_api_key is not None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
