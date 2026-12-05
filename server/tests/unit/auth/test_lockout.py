from datetime import timedelta

import pytest

from kahiye.auth.lockout import LOCK_AFTER, lockout_duration


def test_lock_after_five() -> None:
    assert LOCK_AFTER == 5


@pytest.mark.parametrize(
    ("n", "minutes"),
    [(1, 15), (2, 30), (3, 60), (4, 120), (5, 240), (6, 480), (7, 960), (8, 1440), (12, 1440)],
)
def test_lockout_doubles_to_24h(n: int, minutes: int) -> None:
    assert lockout_duration(n) == timedelta(minutes=minutes)


def test_lockout_huge_count_does_not_overflow() -> None:
    assert lockout_duration(10_000) == timedelta(hours=24)
