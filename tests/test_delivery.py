"""Classification of every aiogram error into a delivery outcome."""

from __future__ import annotations

import socket

import aiohttp
import pytest
from aiogram.exceptions import (
    ClientDecodeError,
    RestartingTelegram,
    TelegramBadRequest,
    TelegramEntityTooLarge,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.methods import SendMessage

from bot.models import AttemptOutcome
from bot.services.publishing import classify_exception, text_length, validate_text

M = SendMessage(chat_id=1, text="x")


def network_error(original: BaseException) -> TelegramNetworkError:
    err = TelegramNetworkError(method=M, message=str(original))
    err.original = original
    return err


async def real_connector_error() -> aiohttp.ClientConnectorError:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    async with aiohttp.ClientSession() as http:
        try:
            await http.get(f"http://127.0.0.1:{port}/")
        except aiohttp.ClientConnectorError as exc:
            return exc
    raise AssertionError("expected a connection error")


@pytest.mark.parametrize(
    ("exc", "outcome", "code", "lost"),
    [
        (
            TelegramRetryAfter(method=M, message="flood", retry_after=5),
            AttemptOutcome.RETRY,
            "flood_control",
            False,
        ),
        (
            TelegramUnauthorizedError(method=M, message="Unauthorized"),
            AttemptOutcome.RETRY,
            "bot_unauthorized",
            False,
        ),
        (
            TelegramForbiddenError(method=M, message="bot was kicked"),
            AttemptOutcome.REJECTED,
            "forbidden",
            True,
        ),
        (
            TelegramBadRequest(method=M, message="Bad Request: chat not found"),
            AttemptOutcome.REJECTED,
            "bad_request",
            True,
        ),
        (
            TelegramBadRequest(method=M, message="Bad Request: message is too long"),
            AttemptOutcome.REJECTED,
            "bad_request",
            False,
        ),
        (
            TelegramEntityTooLarge(method=M, message="too large"),
            AttemptOutcome.REJECTED,
            "entity_too_large",
            False,
        ),
        (
            TelegramServerError(method=M, message="Bad Gateway"),
            AttemptOutcome.UNKNOWN,
            "server_error",
            False,
        ),
        (
            RestartingTelegram(method=M, message="restart"),
            AttemptOutcome.UNKNOWN,
            "server_error",
            False,
        ),
        (network_error(TimeoutError()), AttemptOutcome.UNKNOWN, "timeout", False),
        (
            network_error(aiohttp.ServerDisconnectedError()),
            AttemptOutcome.UNKNOWN,
            "network_error",
            False,
        ),
        (
            ClientDecodeError("bad json", ValueError(), "{"),
            AttemptOutcome.UNKNOWN,
            "bad_response",
            False,
        ),
        (RuntimeError("boom"), AttemptOutcome.UNKNOWN, "unexpected_error", False),
    ],
)
def test_classification(exc, outcome, code, lost):
    result = classify_exception(exc)
    assert (result.outcome, result.error_code, result.channel_lost) == (outcome, code, lost)


async def test_refused_connection_is_retryable():
    result = classify_exception(network_error(await real_connector_error()))
    assert result.outcome is AttemptOutcome.RETRY and result.error_code == "connect_failed"


def test_flood_control_carries_wait():
    assert (
        classify_exception(TelegramRetryAfter(method=M, message="", retry_after=9)).retry_after == 9
    )


def test_text_limits_count_utf16_units():
    assert text_length("abc") == 3 and text_length("🙂") == 2
    assert validate_text("a" * 4096) is None
    assert validate_text("a" * 4097) == "text_too_long"
    assert validate_text("🙂" * 2049) == "text_too_long"
    assert validate_text(" \n") == "empty_text"
