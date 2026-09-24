"""What a failed Telegram call means for a post.

Telegram's Bot API has no idempotency key for sendMessage, and a bot cannot
read its channel's history to check whether a message went out. So the only
safe rule is: retry automatically only when the request certainly did not
create a message. Everything else is either a definite rejection or an
`unknown` result that a person resolves.

| Error                                   | Sent?        | Outcome  |
|-----------------------------------------|--------------|----------|
| 429 flood control (TelegramRetryAfter)  | no           | retry    |
| connection never established            | no           | retry    |
| 401 bot token rejected                  | no           | retry    |
| other 4xx answer from Telegram          | no           | rejected |
| 5xx, timeout, broken connection, bad    | maybe        | unknown  |
| response body, unexpected exception     |              |          |
"""

from __future__ import annotations

from dataclasses import dataclass

import aiohttp
from aiogram.exceptions import (
    ClientDecodeError,
    TelegramAPIError,
    TelegramBadRequest,
    TelegramConflictError,
    TelegramEntityTooLarge,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)

from bot.models import AttemptOutcome

# Telegram counts message length in UTF-16 code units.
TELEGRAM_TEXT_LIMIT = 4096

# BadRequest descriptions that mean the bot can no longer post to the chat.
_CHANNEL_LOST_MARKERS = (
    "chat not found",
    "not enough rights",
    "need administrator rights",
    "bot is not a member",
    "chat_write_forbidden",
    "have no rights to send",
)


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    outcome: AttemptOutcome
    message_id: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    # Seconds Telegram asked us to wait (flood control), if it said so.
    retry_after: float | None = None
    # True when the error means the bot lost access to the channel.
    channel_lost: bool = False

    @classmethod
    def sent(cls, message_id: int) -> DeliveryResult:
        return cls(AttemptOutcome.SENT, message_id=message_id)


def text_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def validate_text(text: str) -> str | None:
    """Return an error code if Telegram would certainly reject the text."""
    if not text.strip():
        return "empty_text"
    if text_length(text) > TELEGRAM_TEXT_LIMIT:
        return "text_too_long"
    return None


def _message(exc: BaseException) -> str:
    return str(exc)[:1000]


def classify_exception(exc: BaseException) -> DeliveryResult:
    # Order matters: several aiogram errors subclass others.
    if isinstance(exc, TelegramRetryAfter):
        return DeliveryResult(
            AttemptOutcome.RETRY,
            error_code="flood_control",
            error_message=_message(exc),
            retry_after=float(exc.retry_after),
        )
    if isinstance(exc, TelegramEntityTooLarge):  # subclass of TelegramNetworkError
        return DeliveryResult(
            AttemptOutcome.REJECTED, error_code="entity_too_large", error_message=_message(exc)
        )
    if isinstance(exc, TelegramNetworkError):
        original = getattr(exc, "original", None)
        if isinstance(original, aiohttp.ClientConnectorError):
            # TCP/TLS connection was never established: the request did not leave.
            return DeliveryResult(
                AttemptOutcome.RETRY, error_code="connect_failed", error_message=_message(exc)
            )
        code = "timeout" if isinstance(original, TimeoutError) else "network_error"
        return DeliveryResult(AttemptOutcome.UNKNOWN, error_code=code, error_message=_message(exc))
    if isinstance(exc, TelegramUnauthorizedError):
        # The token was refused before anything was sent. Fixing it is an ops
        # task; retrying with backoff keeps the post until attempts run out.
        return DeliveryResult(
            AttemptOutcome.RETRY, error_code="bot_unauthorized", error_message=_message(exc)
        )
    if isinstance(exc, TelegramForbiddenError):
        return DeliveryResult(
            AttemptOutcome.REJECTED,
            error_code="forbidden",
            error_message=_message(exc),
            channel_lost=True,
        )
    if isinstance(exc, TelegramMigrateToChat):
        return DeliveryResult(
            AttemptOutcome.REJECTED,
            error_code="chat_migrated",
            error_message=_message(exc),
            channel_lost=True,
        )
    if isinstance(exc, TelegramBadRequest | TelegramNotFound | TelegramConflictError):
        text = str(exc).lower()
        lost = any(marker in text for marker in _CHANNEL_LOST_MARKERS)
        return DeliveryResult(
            AttemptOutcome.REJECTED,
            error_code="bad_request" if isinstance(exc, TelegramBadRequest) else "not_found",
            error_message=_message(exc),
            channel_lost=lost,
        )
    if isinstance(exc, TelegramServerError):
        return DeliveryResult(
            AttemptOutcome.UNKNOWN, error_code="server_error", error_message=_message(exc)
        )
    if isinstance(exc, TelegramAPIError):
        return DeliveryResult(
            AttemptOutcome.UNKNOWN, error_code="api_error", error_message=_message(exc)
        )
    if isinstance(exc, ClientDecodeError):
        return DeliveryResult(
            AttemptOutcome.UNKNOWN, error_code="bad_response", error_message=_message(exc)
        )
    return DeliveryResult(
        AttemptOutcome.UNKNOWN,
        error_code="unexpected_error",
        error_message=f"{type(exc).__name__}: {_message(exc)}",
    )
