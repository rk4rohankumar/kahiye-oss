from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

KEEP = timedelta(days=30)
THROTTLE_KEEP = timedelta(hours=24)

_PURGES = {
    "sessions": "DELETE FROM app.user_sessions WHERE revoked_at < :old OR absolute_expires_at < :old",
    "tokens": "DELETE FROM app.auth_tokens WHERE consumed_at < :old OR expires_at < :old",
    "throttle": "DELETE FROM app.auth_throttle WHERE window_started_at < :throttle_old",
}


async def purge(auth_db: AsyncEngine, now: datetime) -> dict[str, int]:
    params = {"old": now - KEEP, "throttle_old": now - THROTTLE_KEEP}
    counts: dict[str, int] = {}
    async with auth_db.begin() as conn:
        for name, sql in _PURGES.items():
            counts[name] = (await conn.execute(text(sql), params)).rowcount
    return counts
