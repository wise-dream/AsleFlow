"""Drafting posts with an OpenAI-compatible Chat Completions API.

Changes from the 2025 prototype: the model is configured, not chosen by a
subscription; failures raise `AIError` with a reason instead of returning
`None`; and without an API key AI drafting is switched off and the bot says so,
instead of silently returning canned template text.
"""

from __future__ import annotations

import enum
import json
import logging
from dataclasses import dataclass
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)


class Style(enum.StrEnum):
    FRIENDLY = "friendly"
    FORMAL = "formal"
    HUMOROUS = "humorous"


class Length(enum.StrEnum):
    SHORT = "short"
    MEDIUM = "medium"
    LONG = "long"


LANGUAGES = {"ru": "Russian", "en": "English"}

_STYLE_TEXT = {
    Style.FRIENDLY: "friendly and plain-spoken",
    Style.FORMAL: "formal and businesslike",
    Style.HUMOROUS: "light and humorous",
}
# Character targets keep every length well under Telegram's 4096 limit.
_LENGTH_TEXT = {
    Length.SHORT: "300-500 characters",
    Length.MEDIUM: "600-1000 characters",
    Length.LONG: "1200-2000 characters",
}

SYSTEM_PROMPT = (
    "You write posts for a Telegram channel. Reply with the post text only: "
    "no preface, no explanations, no surrounding quotes. The post is published "
    "as plain text, so do not use Markdown or HTML markup. Emojis are fine in "
    "moderation. Do not invent facts, numbers, quotes or links; if the request "
    "lacks details, write around them instead of making them up."
)


class AIError(Exception):
    """`code`: not_configured, timeout, network, auth, rate_limited,
    provider_error, bad_request, bad_response, empty_response."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code if detail is None else f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class PostRequest:
    topic: str
    style: Style = Style.FRIENDLY
    length: Length = Length.MEDIUM
    language: str = "en"
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class GeneratedText:
    text: str
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    truncated: bool  # the model hit the output token limit


def build_messages(request: PostRequest) -> list[dict[str, str]]:
    language = LANGUAGES.get(request.language, "English")
    lines = [
        f"Topic: {request.topic.strip()}",
        f"Language: {language}",
        f"Tone: {_STYLE_TEXT[request.style]}",
        f"Length: {_LENGTH_TEXT[request.length]}",
        "Structure: a short first line that works as a headline, the body, "
        "and one closing line (a question or a call to action).",
    ]
    if request.notes and request.notes.strip():
        lines.append(f"Extra instructions from the editor: {request.notes.strip()}")
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(lines)},
    ]


class OpenAIService:
    def __init__(
        self,
        *,
        api_key: str | None,
        model: str,
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: float = 60,
        max_output_tokens: int = 800,
        temperature: float | None = None,
    ) -> None:
        self._api_key = api_key
        self.model = model
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._max_output_tokens = max_output_tokens
        self._temperature = temperature

    @property
    def enabled(self) -> bool:
        return bool(self._api_key)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}

    async def generate_post(self, request: PostRequest) -> GeneratedText:
        if not self.enabled:
            raise AIError("not_configured")
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": build_messages(request),
            "max_completion_tokens": self._max_output_tokens,
        }
        if self._temperature is not None:
            payload["temperature"] = self._temperature

        status, body = await self._post("/chat/completions", payload)
        if status != 200:
            raise _http_error(status, body)
        try:
            data = json.loads(body)
            choice = data["choices"][0]
            text = (choice["message"].get("content") or "").strip()
            usage = data.get("usage") or {}
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise AIError("bad_response", str(exc)) from exc
        if not text:
            raise AIError("empty_response", choice.get("finish_reason"))
        result = GeneratedText(
            text=text,
            model=data.get("model") or self.model,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            truncated=choice.get("finish_reason") == "length",
        )
        logger.info(
            "AI draft: model=%s prompt_tokens=%s completion_tokens=%s truncated=%s",
            result.model,
            result.prompt_tokens,
            result.completion_tokens,
            result.truncated,
        )
        return result

    async def check(self) -> bool:
        """Cheap connectivity/auth check (lists models; spends no tokens)."""
        if not self.enabled:
            return False
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as http,
                http.get(f"{self._base_url}/models", headers=self._headers()) as resp,
            ):
                return resp.status == 200
        except (TimeoutError, aiohttp.ClientError):
            return False

    async def _post(self, path: str, payload: dict[str, Any]) -> tuple[int, str]:
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as http,
                http.post(self._base_url + path, json=payload, headers=self._headers()) as resp,
            ):
                return resp.status, await resp.text()
        except TimeoutError as exc:
            raise AIError("timeout") from exc
        except aiohttp.ClientError as exc:
            raise AIError("network", type(exc).__name__) from exc


def _http_error(status: int, body: str) -> AIError:
    try:
        detail = json.loads(body)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        detail = body[:200]
    if status in (401, 403):
        return AIError("auth", detail)
    if status == 429:
        return AIError("rate_limited", detail)
    if status >= 500:
        return AIError("provider_error", detail)
    return AIError("bad_request", detail)
