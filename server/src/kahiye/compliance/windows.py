from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from kahiye.contracts import HoursWindow, Weekday

WEEKDAYS: tuple[Weekday, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
LOOKAHEAD_DAYS = 8


def in_window(windows: Sequence[HoursWindow], zone: ZoneInfo, now: datetime) -> bool:
    local = now.astimezone(zone)
    day, clock = WEEKDAYS[local.weekday()], local.time()
    return any(
        day in window.days and time.fromisoformat(window.start) <= clock < time.fromisoformat(window.end)
        for window in windows
    )


def next_window_start(windows: Sequence[HoursWindow], zone: ZoneInfo, now: datetime) -> datetime:
    if in_window(windows, zone, now):
        return now
    today = now.astimezone(zone).date()
    starts = [
        datetime.combine(day, time.fromisoformat(window.start), tzinfo=zone)
        for day in (today + timedelta(days=offset) for offset in range(LOOKAHEAD_DAYS))
        for window in windows
        if WEEKDAYS[day.weekday()] in window.days
    ]
    upcoming = [start for start in starts if start > now]
    if not upcoming:
        raise ValueError(f"no calling window starts within {LOOKAHEAD_DAYS} days")
    return min(upcoming).astimezone(UTC)
