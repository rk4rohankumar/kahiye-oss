from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.auth.service import normalise_email


@dataclass(frozen=True)
class Limit:
    max: int
    window: timedelta


LOGIN_IP = Limit(20, timedelta(minutes=15))
RESET_EMAIL = Limit(3, timedelta(hours=1))
RESET_IP = Limit(10, timedelta(hours=1))
TOKEN_IP = Limit(20, timedelta(minutes=15))
VOICE_SAMPLE_USER = Limit(30, timedelta(hours=1))
TEST_CALL_REQUESTER = Limit(20, timedelta(hours=1))


def login_ip_key(ip: str) -> str:
    return f"login:ip:{ip}"


def reset_email_key(email: str) -> str:
    return f"reset:email:{normalise_email(email)}"


def reset_ip_key(ip: str) -> str:
    return f"reset:ip:{ip}"


def token_ip_key(ip: str) -> str:
    return f"token:ip:{ip}"


def voice_sample_user_key(user_id: UUID) -> str:
    return f"voice_sample:user:{user_id}"


def voice_sample_api_key_key(key_id: UUID) -> str:
    return f"voice_sample:key:{key_id}"


def test_call_user_key(user_id: UUID) -> str:
    return f"test_call:user:{user_id}"


def test_call_api_key_key(key_id: UUID) -> str:
    return f"test_call:key:{key_id}"


_HIT = text(
    """
    INSERT INTO app.auth_throttle (bucket_key, window_started_at, attempts) VALUES (:k, :now, 1)
    ON CONFLICT (bucket_key) DO UPDATE SET
      attempts = CASE WHEN auth_throttle.window_started_at <= :cutoff THEN 1 ELSE auth_throttle.attempts + 1 END,
      window_started_at = CASE WHEN auth_throttle.window_started_at <= :cutoff THEN :now
                               ELSE auth_throttle.window_started_at END,
      updated_at = now()
    RETURNING attempts, window_started_at
    """
)


async def hit(auth_db: AsyncEngine, key: str, limit: Limit, now: datetime) -> int | None:
    """Count one attempt; seconds until the window reopens when over the limit, else None."""
    async with auth_db.begin() as conn:
        row = (await conn.execute(_HIT, {"k": key, "now": now, "cutoff": now - limit.window})).one()
    if row.attempts <= limit.max:
        return None
    return max(1, int((row.window_started_at + limit.window - now).total_seconds()))
