from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from kahiye.auth import throttle
from kahiye.core.db import create_engine

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)


async def test_twenty_first_login_attempt_in_window_is_throttled(auth_engine):
    for _ in range(20):
        assert await throttle.hit(auth_engine, throttle.login_ip_key("1.2.3.4"), throttle.LOGIN_IP, NOW) is None
    later = NOW + timedelta(seconds=100)
    assert await throttle.hit(auth_engine, throttle.login_ip_key("1.2.3.4"), throttle.LOGIN_IP, later) == 800
    assert await throttle.hit(auth_engine, throttle.login_ip_key("5.6.7.8"), throttle.LOGIN_IP, later) is None


async def test_window_resets_after_15_minutes(auth_engine):
    for _ in range(21):
        await throttle.hit(auth_engine, "k", throttle.LOGIN_IP, NOW)
    assert await throttle.hit(auth_engine, "k", throttle.LOGIN_IP, NOW + timedelta(minutes=14, seconds=59)) == 1
    assert await throttle.hit(auth_engine, "k", throttle.LOGIN_IP, NOW + timedelta(minutes=15)) is None
    async with auth_engine.connect() as conn:
        attempts = (await conn.execute(text("select attempts from app.auth_throttle where bucket_key = 'k'"))).scalar()
    assert attempts == 1


async def test_counter_is_shared_by_two_engines(auth_engine, pg):
    other = create_engine(pg.app_auth_dsn)
    try:
        for _ in range(10):
            assert await throttle.hit(auth_engine, "shared", throttle.LOGIN_IP, NOW) is None
            assert await throttle.hit(other, "shared", throttle.LOGIN_IP, NOW) is None
        assert await throttle.hit(auth_engine, "shared", throttle.LOGIN_IP, NOW) == 900
    finally:
        await other.dispose()


async def test_keys_normalise_email_and_ip(auth_engine):
    assert throttle.reset_email_key("User@X.com ") == throttle.reset_email_key("user@x.com")
    assert throttle.login_ip_key("1.2.3.4") != throttle.reset_ip_key("1.2.3.4")
    for _ in range(3):
        await throttle.hit(auth_engine, throttle.reset_email_key(" USER@x.com"), throttle.RESET_EMAIL, NOW)
    assert await throttle.hit(auth_engine, throttle.reset_email_key("user@x.com"), throttle.RESET_EMAIL, NOW) == 3600
