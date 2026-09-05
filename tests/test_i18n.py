"""Catalog consistency: every key the code uses exists in every language,
and every language has the same keys and placeholders."""

from __future__ import annotations

import re
import string
from pathlib import Path

from bot.i18n import Raw, Translator, load_catalogs
from bot.models import PostStatus
from bot.services.ai import Length, Style

ROOT = Path(__file__).resolve().parent.parent / "bot"
LITERAL_KEY = re.compile(r"""\bt\(\s*"([a-z_.]+)"|button_variants\("([a-z_.]+)"\)""")

# Keys built at runtime (f-strings), listed with all their values.
DYNAMIC = (
    [f"post.status.{s.value}" for s in PostStatus]
    + [f"ai.style.{s.value}" for s in Style]
    + [f"ai.length.{n.value}" for n in Length]
    + [
        f"ai.error.{c}"
        for c in (
            "not_configured",
            "timeout",
            "network",
            "auth",
            "rate_limited",
            "provider_error",
            "bad_request",
            "bad_response",
            "empty_response",
        )
    ]
    + [
        f"accounts.check.{c}"
        for c in (
            "ok",
            "not_found",
            "not_channel",
            "bot_not_admin",
            "bot_cannot_post",
            "user_not_admin",
            "user_cannot_post",
            "telegram_error",
        )
    ]
    + [
        f"posts.error.{c}"
        for c in (
            "empty_text",
            "text_too_long",
            "empty_topic",
            "in_past",
            "too_far",
            "account_not_found",
            "channel_invalid",
            "not_found",
            "invalid_state",
            "post_error",
        )
    ]
    + [f"posts.resolved.{a}" for a in ("published", "retry", "draft")]
    + [
        f"command.{c}"
        for c in ("posts", "new", "accounts", "settings", "about", "ai_status", "help", "cancel")
    ]
    + [
        "accounts.add.connected",
        "accounts.add.refreshed",
        "ai.status.ok",
        "ai.status.failed",
        "posts.delete_confirm",
        "posts.delete_confirm_published",
        "schedule.in_1h",
        "schedule.in_3h",
        "schedule.tomorrow_9",
    ]
)


def used_keys() -> set[str]:
    keys = set(DYNAMIC)
    for path in ROOT.rglob("*.py"):
        for match in LITERAL_KEY.finditer(path.read_text(encoding="utf-8")):
            keys.add(match.group(1) or match.group(2))
    return keys


def placeholders(template: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(template) if name}


def test_all_used_keys_exist_in_every_locale():
    catalogs = load_catalogs()
    assert set(catalogs) == {"en", "ru"}
    for locale, catalog in catalogs.items():
        missing = used_keys() - set(catalog)
        assert not missing, f"{locale}: missing {sorted(missing)}"


def test_locales_have_same_keys_and_placeholders():
    en, ru = load_catalogs()["en"], load_catalogs()["ru"]
    assert set(en) == set(ru)
    for key in en:
        assert placeholders(en[key]) == placeholders(ru[key]), key


def test_values_are_escaped_unless_raw():
    t = Translator("en")
    assert (
        t("accounts.view.title", title="<b>x</b> & y") == "<b>📢 &lt;b&gt;x&lt;/b&gt; &amp; y</b>"
    )
    assert t("posts.view.header", id=1, status=Raw("<i>ok</i>")) == "<b>Post #1</b> · <i>ok</i>"


def test_unknown_locale_falls_back_to_english():
    assert Translator("de")("common.no") == "No"
