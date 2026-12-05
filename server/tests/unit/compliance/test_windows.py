from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from kahiye.compliance import in_window, next_window_start
from kahiye.contracts import HoursWindow

IST = ZoneInfo("Asia/Kolkata")
EVERY_DAY = HoursWindow(days=["mon", "tue", "wed", "thu", "fri", "sat", "sun"], start="09:00", end="21:00")
WEEKDAYS_ONLY = HoursWindow(days=["mon", "tue", "wed", "thu", "fri"], start="09:00", end="21:00")


def ist(*args: int) -> datetime:
    return datetime(*args, tzinfo=IST)


def test_inside_window_is_now():
    now = ist(2026, 10, 5, 12, 0)
    assert in_window([EVERY_DAY], IST, now)
    assert next_window_start([EVERY_DAY], IST, now) == now


def test_start_is_inclusive():
    now = ist(2026, 10, 5, 9, 0)
    assert in_window([EVERY_DAY], IST, now)
    assert next_window_start([EVERY_DAY], IST, now) == now


def test_end_is_exclusive():
    now = ist(2026, 10, 5, 21, 0)
    assert not in_window([EVERY_DAY], IST, now)
    assert next_window_start([EVERY_DAY], IST, now) == ist(2026, 10, 6, 9, 0)


def test_before_the_window_gives_today_start():
    assert next_window_start([EVERY_DAY], IST, ist(2026, 10, 5, 8, 59, 59)) == ist(2026, 10, 5, 9, 0)


def test_after_the_window_gives_tomorrow_start():
    assert next_window_start([EVERY_DAY], IST, ist(2026, 10, 5, 23, 30)) == ist(2026, 10, 6, 9, 0)


def test_excluded_weekday_is_skipped():
    saturday = ist(2026, 10, 10, 12, 0)
    assert not in_window([WEEKDAYS_ONLY], IST, saturday)
    assert next_window_start([WEEKDAYS_ONLY], IST, saturday) == ist(2026, 10, 12, 9, 0)


def test_union_of_windows():
    morning = HoursWindow(days=["mon"], start="09:00", end="12:00")
    evening = HoursWindow(days=["mon"], start="17:00", end="20:00")
    assert in_window([morning, evening], IST, ist(2026, 10, 5, 18, 0))
    assert next_window_start([morning, evening], IST, ist(2026, 10, 5, 13, 0)) == ist(2026, 10, 5, 17, 0)
    assert next_window_start([evening, morning], IST, ist(2026, 10, 5, 13, 0)) == ist(2026, 10, 5, 17, 0)


def test_dst_zone_gets_the_local_start():
    new_york = ZoneInfo("America/New_York")
    now = datetime(2026, 11, 1, 2, 0, tzinfo=UTC)
    start = next_window_start([EVERY_DAY], new_york, now)
    assert start == datetime(2026, 11, 1, 14, 0, tzinfo=UTC)
    assert start.tzinfo is UTC


def test_window_is_read_in_the_given_zone():
    now = datetime(2026, 10, 5, 4, 0, tzinfo=UTC)
    assert in_window([EVERY_DAY], IST, now)
    assert not in_window([EVERY_DAY], ZoneInfo("America/New_York"), now)
