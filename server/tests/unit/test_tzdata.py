from datetime import datetime, timedelta
from importlib.metadata import version
from zoneinfo import ZoneInfo


def test_iana_zones_resolve_from_the_pinned_tzdata():
    assert version("tzdata") == "2026.4"
    assert ZoneInfo("Asia/Kolkata").utcoffset(datetime(2026, 11, 17)) == timedelta(hours=5, minutes=30)
    assert ZoneInfo("America/New_York").utcoffset(datetime(2026, 11, 2)) == timedelta(hours=-5)
