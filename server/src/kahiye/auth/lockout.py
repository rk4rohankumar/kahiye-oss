from datetime import timedelta

LOCK_AFTER = 5
_BASE = timedelta(minutes=15)
_CAP = timedelta(hours=24)


def lockout_duration(lockout_count: int) -> timedelta:
    """Lock length for the nth lockout (1-based): 15 min doubling, capped at 24 h."""
    if lockout_count < 1:
        raise ValueError("lockout_count must be at least 1")
    return min(_BASE * 2 ** min(lockout_count - 1, 16), _CAP)
