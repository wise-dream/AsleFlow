"""Database schema.

Stage 1 keeps only what the running bot uses: operators, the Telegram channels
they connected, posts and a log of publication attempts. Billing, referral,
workflow and analytics tables from the 2025 prototype were removed with the
features (nothing wrote to most of them).
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Deterministic constraint names keep Alembic migrations reproducible.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PostStatus(enum.StrEnum):
    DRAFT = "draft"  # editable, not queued
    SCHEDULED = "scheduled"  # queued; picked up when next_attempt_at <= now
    PUBLISHING = "publishing"  # claimed by a publisher; a send may be in flight
    PUBLISHED = "published"  # Telegram confirmed the message (or the operator did)
    FAILED = "failed"  # Telegram rejected it, or retries ran out; nothing was sent
    UNKNOWN = "unknown"  # the send may or may not have happened; operator decides


class PostSource(enum.StrEnum):
    MANUAL = "manual"
    AI = "ai"


class AttemptOutcome(enum.StrEnum):
    SENT = "sent"
    REJECTED = "rejected"  # Telegram answered with a definite error; not sent
    RETRY = "retry"  # definitely not sent (flood control, no connection); will retry
    UNKNOWN = "unknown"  # request may have reached Telegram; result not known


def _enum(cls: type[enum.StrEnum], name: str) -> Enum:
    return Enum(cls, name=name, values_callable=lambda e: [m.value for m in e])


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))
    # NULL until the operator picks a language in the bot.
    language: Mapped[str | None] = mapped_column(String(5))
    # IANA name; NULL means "use DEFAULT_TIMEZONE".
    timezone: Mapped[str | None] = mapped_column(String(64))

    social_accounts: Mapped[list[SocialAccount]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )


class SocialAccount(TimestampMixin, Base):
    """A publishing target. Stage 1 supports Telegram channels only."""

    __tablename__ = "social_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    platform: Mapped[str] = mapped_column(String(20), nullable=False, server_default="telegram")
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))
    # False once Telegram refused a post because the bot lost its rights.
    is_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    rights_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)

    user: Mapped[User] = relationship(back_populates="social_accounts")
    posts: Mapped[list[Post]] = relationship(
        back_populates="social_account", cascade="all, delete-orphan", passive_deletes=True
    )

    __table_args__ = (UniqueConstraint("user_id", "platform", "chat_id"),)


class Post(TimestampMixin, Base):
    __tablename__ = "posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    social_account_id: Mapped[int] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Internal label shown in lists; only `content` is published.
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[PostSource] = mapped_column(
        _enum(PostSource, "post_source"), nullable=False, server_default=PostSource.MANUAL.value
    )
    ai_model: Mapped[str | None] = mapped_column(String(100))

    status: Mapped[PostStatus] = mapped_column(
        _enum(PostStatus, "post_status"), nullable=False, server_default=PostStatus.DRAFT.value
    )
    # What the operator asked for; kept for display.
    scheduled_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the publisher may next pick the post up (scheduled_time, or later after a retry).
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Attempts in the current scheduling round (reset when the operator reschedules).
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Set while status = publishing. The token fences out a publisher whose
    # claim expired: its late result cannot overwrite a newer decision.
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))

    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    last_error: Mapped[str | None] = mapped_column(Text)

    social_account: Mapped[SocialAccount] = relationship(back_populates="posts")
    attempts_log: Mapped[list[PublicationAttempt]] = relationship(
        back_populates="post",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="PublicationAttempt.id",
    )

    __table_args__ = (
        Index("ix_posts_due", "status", "next_attempt_at"),
        CheckConstraint(
            "status <> 'scheduled' OR next_attempt_at IS NOT NULL", name="scheduled_has_due_time"
        ),
        CheckConstraint(
            "status <> 'publishing' OR (claim_token IS NOT NULL AND claimed_at IS NOT NULL)",
            name="publishing_is_claimed",
        ),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
    )


class PublicationAttempt(Base):
    """One row per send attempt, written in the same transaction as the claim,
    before the request goes out. `attempt_no` counts attempts within the
    current scheduling round (it restarts when the operator reschedules)."""

    __tablename__ = "publication_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    claim_token: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[AttemptOutcome | None] = mapped_column(_enum(AttemptOutcome, "attempt_outcome"))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)

    post: Mapped[Post] = relationship(back_populates="attempts_log")
