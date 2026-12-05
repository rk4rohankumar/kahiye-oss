from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from kahiye.compiler import in_hours, targets_in_hours
from kahiye.contracts import HoursWindow
from kahiye.contracts.agent import TransferTarget

IST = ZoneInfo("Asia/Kolkata")
NEW_YORK = ZoneInfo("America/New_York")
WINDOW = HoursWindow(days=["mon", "tue"], start="09:00", end="18:00")


@pytest.mark.parametrize(
    "now, tz, expected",
    [
        pytest.param(datetime(2026, 10, 5, 3, 30, tzinfo=UTC), IST, True, id="start-inclusive"),
        pytest.param(datetime(2026, 10, 5, 12, 29, tzinfo=UTC), IST, True, id="last-minute"),
        pytest.param(datetime(2026, 10, 5, 12, 30, tzinfo=UTC), IST, False, id="end-exclusive"),
        pytest.param(datetime(2026, 10, 5, 3, 29, tzinfo=UTC), IST, False, id="before-start"),
        pytest.param(datetime(2026, 10, 7, 6, 0, tzinfo=UTC), IST, False, id="wrong-weekday"),
        pytest.param(datetime(2026, 10, 5, 4, 0, tzinfo=UTC), NEW_YORK, False, id="tenant-timezone-midnight"),
        pytest.param(datetime(2026, 10, 5, 14, 0, tzinfo=UTC), NEW_YORK, True, id="tenant-timezone-morning"),
    ],
)
def test_in_hours_window_edges(now, tz, expected):
    assert in_hours(WINDOW, now, tz) is expected


def test_24x7_is_always_in_hours_and_targets_keep_their_order():
    now = datetime(2026, 10, 7, 21, 0, tzinfo=UTC)
    assert in_hours("24x7", now, IST) is True
    targets = [
        TransferTarget(label="Billing", e164="+919000000005", hours=WINDOW),
        TransferTarget(label="Front desk", e164="+919000000003"),
        TransferTarget(label="Night", e164="+919000000004", urgent=True),
    ]
    assert [t.label for t in targets_in_hours(targets, now, IST)] == ["Front desk", "Night"]
    assert [t.label for t in targets_in_hours(targets, datetime(2026, 10, 5, 4, 0, tzinfo=UTC), IST)] == [
        "Billing",
        "Front desk",
        "Night",
    ]
