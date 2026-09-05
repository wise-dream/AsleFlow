"""Parsing the publication time an operator types, in their own time zone."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_RELATIVE = re.compile(r"^\+\s*(\d{1,4})\s*([mhd])$", re.IGNORECASE)
_UNITS = {"m": "minutes", "h": "hours", "d": "days"}
_TIME = r"(?P<hh>\d{1,2})[:.](?P<mm>\d{2})"
_PATTERNS = (
    re.compile(rf"^{_TIME}$"),
    re.compile(rf"^(?P<d>\d{{1,2}})\.(?P<m>\d{{1,2}})(?:\.(?P<y>\d{{4}}))?\s+{_TIME}$"),
    re.compile(rf"^(?P<y>\d{{4}})-(?P<m>\d{{1,2}})-(?P<d>\d{{1,2}})[ T]{_TIME}$"),
)


class TimeFormatError(ValueError):
    pass


# ZoneInfo raises more than ZoneInfoNotFoundError for odd names: ValueError for
# malformed keys, IsADirectoryError (an OSError) for "Europe", and so on.
_ZONE_ERRORS = (ZoneInfoNotFoundError, ValueError, OSError)


def zone(name: str | None, default: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or default)
    except _ZONE_ERRORS:
        return ZoneInfo(default)


def is_valid_timezone(name: str) -> bool:
    if len(name) > 64:
        return False
    try:
        ZoneInfo(name)
    except _ZONE_ERRORS:
        return False
    return "/" in name or name == "UTC"


def parse_publish_time(text: str, tz: ZoneInfo, now: datetime) -> datetime:
    """Return an aware UTC datetime.

    Accepted: `+30m`, `+2h`, `+1d`; `18:30` (today, or tomorrow if already
    past); `25.12 18:30`, `25.12.2027 18:30`; `2027-12-25 18:30`.
    Wall-clock forms are read in `tz`.
    """
    raw = " ".join(text.strip().split())
    if m := _RELATIVE.match(raw):
        amount, unit = int(m.group(1)), m.group(2).lower()
        return now.astimezone(UTC) + timedelta(**{_UNITS[unit]: amount})

    local_now = now.astimezone(tz)
    for pattern in _PATTERNS:
        if not (m := pattern.match(raw)):
            continue
        parts = m.groupdict()
        try:
            at = time(int(parts["hh"]), int(parts["mm"]))
            if parts.get("d") is None:  # time only
                candidate = datetime.combine(local_now.date(), at, tzinfo=tz)
                if candidate <= local_now:
                    candidate = datetime.combine(
                        local_now.date() + timedelta(days=1), at, tzinfo=tz
                    )
                return candidate.astimezone(UTC)
            year = int(parts["y"]) if parts.get("y") else local_now.year
            day = date(year, int(parts["m"]), int(parts["d"]))
            candidate = datetime.combine(day, at, tzinfo=tz)
            if parts.get("y") is None and candidate <= local_now:
                candidate = datetime.combine(day.replace(year=year + 1), at, tzinfo=tz)
            return candidate.astimezone(UTC)
        except (ValueError, OverflowError) as exc:  # 31.02, 25:00, year 9999 in UTC-5...
            raise TimeFormatError(raw) from exc
    raise TimeFormatError(raw)


def format_local(when: datetime | None, tz: ZoneInfo) -> str:
    if when is None:
        return "—"
    return when.astimezone(tz).strftime("%d.%m.%Y %H:%M")
