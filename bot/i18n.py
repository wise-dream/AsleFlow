"""Message catalogs (bot/locales/*.json) and a small translator.

Values substituted into a message are HTML-escaped unless wrapped in `Raw`,
because bot messages use HTML parse mode and channel titles, topics and post
text come from users or from the LLM.
"""

from __future__ import annotations

import html
import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

LOCALES_DIR = Path(__file__).parent / "locales"
FALLBACK_LOCALE = "en"


class Raw(str):
    """Trusted HTML that must not be escaped."""

    __slots__ = ()


@lru_cache(maxsize=1)
def load_catalogs(directory: Path = LOCALES_DIR) -> dict[str, dict[str, str]]:
    catalogs = {}
    for path in sorted(directory.glob("*.json")):
        with path.open(encoding="utf-8") as fh:
            catalogs[path.stem] = json.load(fh)
    if FALLBACK_LOCALE not in catalogs:
        raise RuntimeError(f"missing fallback catalog {FALLBACK_LOCALE}.json in {directory}")
    return catalogs


def _escape(value: Any) -> Any:
    if isinstance(value, Raw) or not isinstance(value, str):
        return value
    return html.escape(value, quote=False)


class Translator:
    def __init__(self, locale: str, catalogs: dict[str, dict[str, str]] | None = None) -> None:
        self._catalogs = catalogs if catalogs is not None else load_catalogs()
        self.locale = locale if locale in self._catalogs else FALLBACK_LOCALE

    def __call__(self, key: str, /, **kwargs: Any) -> str:
        template = self._catalogs[self.locale].get(key)
        if template is None:
            template = self._catalogs[FALLBACK_LOCALE].get(key)
        if template is None:
            logger.error("missing translation key %r", key)
            return key
        if not kwargs:
            return template
        return template.format(**{name: _escape(value) for name, value in kwargs.items()})

    def variants(self, key: str) -> frozenset[str]:
        """The text of `key` in every locale (to match reply-keyboard buttons)."""
        return frozenset(c[key] for c in self._catalogs.values() if key in c)


def translator_for(locale: str | None, default: str = FALLBACK_LOCALE) -> Translator:
    return Translator(locale or default)


def button_variants(key: str) -> frozenset[str]:
    return Translator(FALLBACK_LOCALE).variants(key)
