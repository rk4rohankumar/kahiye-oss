from collections.abc import Iterable
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from kahiye.contracts import HoursWindow
from kahiye.contracts.agent import TransferTarget

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def in_hours(hours: Literal["24x7"] | HoursWindow, now: datetime, tz: ZoneInfo) -> bool:
    if hours == "24x7":
        return True
    local = now.astimezone(tz)
    return WEEKDAYS[local.weekday()] in hours.days and hours.start <= local.strftime("%H:%M") < hours.end


def targets_in_hours(targets: Iterable[TransferTarget], now: datetime, tz: ZoneInfo) -> list[TransferTarget]:
    return [target for target in targets if in_hours(target.hours, now, tz)]
