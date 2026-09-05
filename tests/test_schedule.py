from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from bot.services.schedule import TimeFormatError, is_valid_timezone, parse_publish_time, zone

ALMATY = ZoneInfo("Asia/Almaty")  # UTC+5, no DST


def at(*args: int, tz=UTC) -> datetime:
    return datetime(*args, tzinfo=tz)


@pytest.mark.parametrize(
    ("text", "now", "expected"),
    [
        ("+30m", at(2027, 1, 1, 10, 0), at(2027, 1, 1, 10, 30)),
        ("+2h", at(2027, 1, 1, 10, 0), at(2027, 1, 1, 12, 0)),
        ("+1d", at(2027, 1, 1, 10, 0), at(2027, 1, 2, 10, 0)),
        # 18:30 in Almaty is 13:30 UTC; still ahead at 10:00 UTC
        ("18:30", at(2027, 1, 1, 10, 0), at(2027, 1, 1, 13, 30)),
        # already past locally -> tomorrow
        ("09:00", at(2027, 1, 1, 10, 0), at(2027, 1, 2, 4, 0)),
        # the prototype crashed on the last day of a month (day + 1)
        ("09:00", at(2027, 1, 31, 10, 0), at(2027, 2, 1, 4, 0)),
        ("09:00", at(2027, 12, 31, 10, 0), at(2028, 1, 1, 4, 0)),
        ("25.12 18:30", at(2027, 1, 1, 10, 0), at(2027, 12, 25, 13, 30)),
        ("01.01 00:00", at(2027, 6, 1, 10, 0), at(2027, 12, 31, 19, 0)),
        ("15.03.2027 9:05", at(2027, 1, 1, 10, 0), at(2027, 3, 15, 4, 5)),
        ("2027-03-15 09:05", at(2027, 1, 1, 10, 0), at(2027, 3, 15, 4, 5)),
    ],
)
def test_parse_publish_time(text, now, expected):
    assert parse_publish_time(text, ALMATY, now) == expected


def test_dst_zone():
    berlin = ZoneInfo("Europe/Berlin")
    # 31 March 2027 is CEST (UTC+2)
    assert parse_publish_time("31.03 12:00", berlin, at(2027, 3, 1)) == at(2027, 3, 31, 10, 0)


@pytest.mark.parametrize(
    "text", ["", "tomorrow", "25:00", "31.02 10:00", "2027-13-01 10:00", "+5y"]
)
def test_bad_input(text):
    with pytest.raises(TimeFormatError):
        parse_publish_time(text, ALMATY, at(2027, 1, 1))


@pytest.mark.parametrize(
    ("text", "tz"),
    [("9999-12-31 23:59", "America/New_York"), ("0001-01-01 00:00", "Asia/Almaty")],
)
def test_dates_outside_the_datetime_range_are_bad_input(text, tz):
    with pytest.raises(TimeFormatError):
        parse_publish_time(text, ZoneInfo(tz), at(2027, 1, 1))


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("Asia/Almaty", True),
        ("UTC", True),
        ("Mars/Olympus", False),
        ("EST", False),
        ("Europe", False),  # a directory in the tz database: IsADirectoryError
        ("../etc/passwd", False),
        ("x" * 5000, False),
    ],
)
def test_timezone_names(name, ok):
    assert is_valid_timezone(name) is ok
    assert isinstance(zone(name, "UTC"), ZoneInfo)  # never raises, falls back to the default
