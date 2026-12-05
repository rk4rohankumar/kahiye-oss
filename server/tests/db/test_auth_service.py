import asyncio
import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from argon2 import PasswordHasher
from factories import insert_user
from sqlalchemy import text

from kahiye.auth import maintenance, service, sessions
from kahiye.auth.passwords import DUMMY_HASH, PasswordRejected, hash_password, verify_password
from kahiye.auth.service import CurrentPasswordWrong, LoginFailed, TokenInvalid
from kahiye.core.db import create_engine

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
PASSWORD = "river-cobalt-lantern-42"
NEW_PASSWORD = "meadow-quartz-ember-77"


@pytest.fixture(scope="session")
def pw_hash() -> str:
    return asyncio.run(hash_password(PASSWORD))


async def row(engine, sql, **params):
    async with engine.connect() as conn:
        return (await conn.execute(text(sql), params)).one()


async def cred(engine, user_id):
    return await row(engine, "select * from app.user_credentials where user_id = :u", u=user_id)


async def try_login(engine, email="a@x.test", password=PASSWORD, now=NOW):
    return await service.login(engine, email, password, ip="10.0.0.1", user_agent="ua", now=now)


async def failing(engine, **kw) -> LoginFailed:
    with pytest.raises(LoginFailed) as caught:
        await try_login(engine, **kw)
    return caught.value


async def reset(engine, email, now=NOW):
    got = await service.request_reset(engine, email, now)
    assert got is not None
    return got


def tok(issued):
    assert issued.token is not None
    return issued.token


async def invite_and_accept(engine, email="a@x.test", now=NOW):
    issued = await service.issue_invite(engine, email, created_by=None, now=now)
    assert issued.token
    return await service.accept_invite(engine, issued.token, PASSWORD, "Alice", ip=None, user_agent=None, now=now)


async def test_email_is_normalised_everywhere(auth_engine, pw_hash):
    first = await service.issue_invite(auth_engine, " Alice@Example.COM ", created_by=None, now=NOW)
    second = await service.issue_invite(auth_engine, "alice@example.com", created_by=None, now=NOW)
    assert first.user.id == second.user.id and first.user.email == "alice@example.com"
    n = await row(auth_engine, "select count(*) from app.users")
    assert n[0] == 1
    assert service.normalise_email("  X@Y.Z ") == "x@y.z"
    await service.accept_invite(auth_engine, tok(second), PASSWORD, "Alice", ip=None, user_agent=None, now=NOW)
    user, _ = await try_login(auth_engine, " ALICE@example.com")
    assert user.email == "alice@example.com"


async def test_every_failure_is_the_same_exception(auth_engine, pw_hash, monkeypatch):
    calls = []
    real = service.verify_password

    async def counting(encoded, password):
        calls.append(encoded)
        return await real(encoded, password)

    monkeypatch.setattr(service, "verify_password", counting)
    await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    await insert_user(auth_engine, email="inv@x.test", status="invited", password_hash=pw_hash)
    await insert_user(auth_engine, email="dis@x.test", status="disabled", password_hash=pw_hash)
    cases = [
        ("nobody@x.test", PASSWORD, DUMMY_HASH),
        ("a@x.test", "wrong-password-here", pw_hash),
        ("inv@x.test", PASSWORD, pw_hash),
        ("dis@x.test", PASSWORD, pw_hash),
    ]
    messages = set()
    for email, password, expected_hash in cases:
        calls.clear()
        err = await failing(auth_engine, email=email, password=password)
        assert calls == [expected_hash], email
        assert not err.lockout_started
        messages.add(str(err))
    assert messages == {"invalid email or password"}
    for _ in range(5):
        await failing(auth_engine, password="wrong-password-here")
    calls.clear()
    assert str(await failing(auth_engine)) == "invalid email or password"
    assert calls == [pw_hash]


async def test_login_refuses_disabled_user_even_with_live_session(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, new = await try_login(auth_engine)
    assert await sessions.validate(auth_engine, new.token, NOW) is not None
    async with auth_engine.begin() as conn:
        await conn.execute(text("update app.users set status = 'disabled' where id = :u"), {"u": uid})
    assert await sessions.validate(auth_engine, new.token, NOW) is None
    assert await sessions.list_sessions(auth_engine, uid, NOW) == []
    await failing(auth_engine)


async def test_fifth_failure_locks_for_15_minutes(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    for _ in range(4):
        assert not (await failing(auth_engine, password="wrong-password-here")).lockout_started
    assert (await cred(auth_engine, uid)).failed_login_count == 4
    err = await failing(auth_engine, password="wrong-password-here")
    assert err.lockout_started and err.email == "a@x.test"
    c = await cred(auth_engine, uid)
    assert (c.locked_until, c.lockout_count, c.failed_login_count) == (NOW + timedelta(minutes=15), 1, 0)
    await failing(auth_engine, now=NOW + timedelta(minutes=14))
    user, _ = await try_login(auth_engine, now=NOW + timedelta(minutes=15))
    assert user.id == uid


async def test_second_lockout_lasts_30_minutes(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    for _ in range(5):
        await failing(auth_engine, password="wrong-password-here")
    later = NOW + timedelta(minutes=16)
    errs = [await failing(auth_engine, password="wrong-password-here", now=later) for _ in range(5)]
    assert errs[-1].lockout_started
    c = await cred(auth_engine, uid)
    assert (c.lockout_count, c.locked_until) == (2, later + timedelta(minutes=30))


async def test_parallel_failures_lock_once_and_email_once(auth_engine, pg, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    other = create_engine(pg.app_auth_dsn)
    try:
        engines = [auth_engine, other, auth_engine, other, auth_engine]
        results = await asyncio.gather(*(failing(e, password="wrong-password-here") for e in engines))
    finally:
        await other.dispose()
    assert [r.lockout_started for r in results].count(True) == 1
    assert (await cred(auth_engine, uid)).lockout_count == 1


async def test_success_clears_failures_and_rehashes(auth_engine):
    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=weak)
    for _ in range(2):
        await failing(auth_engine, password="wrong-password-here")
    async with auth_engine.begin() as conn:
        await conn.execute(text("update app.user_credentials set lockout_count = 1"))
    user, new = await try_login(auth_engine)
    c = await cred(auth_engine, uid)
    assert (c.failed_login_count, c.lockout_count) == (0, 1)
    assert c.password_hash != weak and await verify_password(c.password_hash, PASSWORD)
    assert (await row(auth_engine, "select last_login_at from app.users"))[0] == NOW
    assert new.absolute_expires_at == NOW + timedelta(days=7)


async def test_session_idle_and_absolute_expiry(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, new = await try_login(auth_engine)
    assert await sessions.validate(auth_engine, "bogus", NOW) is None
    t = NOW + timedelta(hours=12) - timedelta(seconds=1)
    info = await sessions.validate(auth_engine, new.token, t)
    assert info and info.user_id == uid and info.ip == "10.0.0.1" and info.last_seen_at == t
    assert await sessions.validate(auth_engine, new.token, t + timedelta(hours=12) - timedelta(seconds=1))
    assert await sessions.validate(auth_engine, new.token, t + timedelta(hours=24)) is None
    # keep it idle-alive up to the absolute limit
    _, other = await try_login(auth_engine)
    step = NOW
    while step < NOW + timedelta(days=7) - timedelta(hours=11):
        step += timedelta(hours=11)
        assert await sessions.validate(auth_engine, other.token, step)
    assert await sessions.validate(auth_engine, other.token, NOW + timedelta(days=7)) is None


async def test_last_seen_refreshes_at_most_every_5_minutes(auth_engine, pw_hash):
    await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, new = await try_login(auth_engine)
    await sessions.validate(auth_engine, new.token, NOW + timedelta(minutes=4, seconds=59))
    r = await row(auth_engine, "select last_seen_at, idle_expires_at from app.user_sessions")
    assert (r.last_seen_at, r.idle_expires_at) == (NOW, NOW + sessions.IDLE)
    t = NOW + timedelta(minutes=5)
    await sessions.validate(auth_engine, new.token, t)
    r = await row(auth_engine, "select last_seen_at, idle_expires_at from app.user_sessions")
    assert (r.last_seen_at, r.idle_expires_at) == (t, t + sessions.IDLE)


async def test_revoke_and_list_sessions(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    other = await insert_user(auth_engine, email="b@x.test", password_hash=pw_hash)
    _, s1 = await try_login(auth_engine)
    _, s2 = await try_login(auth_engine)
    assert len(await sessions.list_sessions(auth_engine, uid, NOW)) == 2
    assert not await sessions.revoke(auth_engine, other, s1.id, "user_revoked", NOW)
    assert await sessions.revoke(auth_engine, uid, s1.id, "logout", NOW)
    assert not await sessions.revoke(auth_engine, uid, s1.id, "logout", NOW)
    assert await sessions.validate(auth_engine, s1.token, NOW) is None
    assert [s.id for s in await sessions.list_sessions(auth_engine, uid, NOW)] == [s2.id]


async def test_invite_token_single_use_and_expires_after_72h(auth_engine):
    user, _ = await invite_and_accept(auth_engine)
    assert user.status == "active" and user.display_name == "Alice"
    issued = await service.issue_invite(auth_engine, "b@x.test", created_by=user.id, now=NOW)
    late = NOW + timedelta(hours=72)
    with pytest.raises(TokenInvalid):
        await service.accept_invite(auth_engine, tok(issued), PASSWORD, "B", ip=None, user_agent=None, now=late)
    ok = NOW + timedelta(hours=72) - timedelta(seconds=1)
    await service.accept_invite(auth_engine, tok(issued), PASSWORD, "B", ip=None, user_agent=None, now=ok)
    with pytest.raises(TokenInvalid):
        await service.accept_invite(auth_engine, tok(issued), PASSWORD, "B", ip=None, user_agent=None, now=ok)
    with pytest.raises(TokenInvalid):
        await service.accept_invite(auth_engine, "nonsense", PASSWORD, "B", ip=None, user_agent=None, now=ok)


async def test_invite_acceptance_enforces_password_policy(auth_engine):
    issued = await service.issue_invite(auth_engine, "alice@x.test", created_by=None, now=NOW)
    for bad in ("short", "alice-and-more-text-1"):
        with pytest.raises(PasswordRejected):
            await service.accept_invite(auth_engine, tok(issued), bad, "A", ip=None, user_agent=None, now=NOW)
    await service.accept_invite(auth_engine, tok(issued), PASSWORD, "A", ip=None, user_agent=None, now=NOW)


async def test_disabled_user_cannot_accept_invite_or_reset(auth_engine):
    issued = await service.issue_invite(auth_engine, "a@x.test", created_by=None, now=NOW)
    async with auth_engine.begin() as conn:
        await conn.execute(text("update app.users set status = 'disabled'"))
    with pytest.raises(TokenInvalid):
        await service.accept_invite(auth_engine, tok(issued), PASSWORD, "A", ip=None, user_agent=None, now=NOW)
    assert (await service.issue_invite(auth_engine, "a@x.test", created_by=None, now=NOW)).token is None


async def test_resend_replaces_previous_invite_token(auth_engine):
    first = await service.issue_invite(auth_engine, "a@x.test", created_by=None, now=NOW)
    second = await service.issue_invite(auth_engine, "a@x.test", created_by=None, now=NOW)
    assert first.token != second.token
    assert (await row(auth_engine, "select count(*) from app.auth_tokens"))[0] == 1
    with pytest.raises(TokenInvalid):
        await service.accept_invite(auth_engine, tok(first), PASSWORD, "A", ip=None, user_agent=None, now=NOW)
    await service.accept_invite(auth_engine, tok(second), PASSWORD, "A", ip=None, user_agent=None, now=NOW)


async def test_reset_revokes_all_sessions_and_clears_lockout(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, s1 = await try_login(auth_engine)
    for _ in range(5):
        await failing(auth_engine, password="wrong-password-here")
    user, token = await reset(auth_engine, " A@x.test")
    assert user.id == uid
    await service.confirm_reset(auth_engine, token, NEW_PASSWORD, NOW)
    c = await cred(auth_engine, uid)
    assert (c.failed_login_count, c.lockout_count, c.locked_until) == (0, 0, None)
    assert await sessions.validate(auth_engine, s1.token, NOW) is None
    reason = (await row(auth_engine, "select revoked_reason from app.user_sessions"))[0]
    assert reason == "password_reset"
    await try_login(auth_engine, password=NEW_PASSWORD)
    with pytest.raises(TokenInvalid):
        await service.confirm_reset(auth_engine, token, NEW_PASSWORD, NOW)


async def test_reset_token_expires_after_30_minutes(auth_engine, pw_hash):
    await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, token = await reset(auth_engine, "a@x.test")
    with pytest.raises(TokenInvalid):
        await service.confirm_reset(auth_engine, token, NEW_PASSWORD, NOW + timedelta(minutes=30))
    _, newer = await reset(auth_engine, "a@x.test")
    with pytest.raises(TokenInvalid):
        await service.confirm_reset(auth_engine, token, NEW_PASSWORD, NOW)
    await service.confirm_reset(auth_engine, newer, NEW_PASSWORD, NOW + timedelta(minutes=29))


async def test_reset_request_ignores_unknown_and_invited_users(auth_engine, pw_hash):
    await insert_user(auth_engine, email="inv@x.test", status="invited")
    await insert_user(auth_engine, email="dis@x.test", status="disabled", password_hash=pw_hash)
    for email in ("nobody@x.test", "inv@x.test", "dis@x.test"):
        assert await service.request_reset(auth_engine, email, NOW) is None
    assert (await row(auth_engine, "select count(*) from app.auth_tokens"))[0] == 0


async def test_password_change_keeps_only_current_session(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, keep = await try_login(auth_engine)
    _, drop = await try_login(auth_engine)
    with pytest.raises(CurrentPasswordWrong):
        await service.change_password(auth_engine, uid, keep.id, "wrong-password-here", NEW_PASSWORD, NOW)
    with pytest.raises(PasswordRejected):
        await service.change_password(auth_engine, uid, keep.id, PASSWORD, "short", NOW)
    await service.change_password(auth_engine, uid, keep.id, PASSWORD, NEW_PASSWORD, NOW)
    assert await sessions.validate(auth_engine, keep.token, NOW)
    assert await sessions.validate(auth_engine, drop.token, NOW) is None
    assert (await row(auth_engine, "select revoked_reason from app.user_sessions where id = :i", i=drop.id))[0] == (
        "password_changed"
    )
    await try_login(auth_engine, password=NEW_PASSWORD)


async def test_grant_platform_admin_is_idempotent(auth_engine):
    first = await service.grant_platform_admin(auth_engine, "Root@x.test", NOW)
    assert first.user.is_platform_admin and first.token
    again = await service.grant_platform_admin(auth_engine, "root@x.test", NOW)
    assert again.user.id == first.user.id and again.token and again.token != first.token
    await service.accept_invite(auth_engine, tok(again), PASSWORD, "Root", ip=None, user_agent=None, now=NOW)
    final = await service.grant_platform_admin(auth_engine, "root@x.test", NOW)
    assert final.token is None and final.user.is_platform_admin and final.user.status == "active"
    fetched = await service.get_user(auth_engine, first.user.id)
    assert fetched and fetched.email == "root@x.test"


async def test_purge_removes_only_old_rows(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    old, recent = NOW - timedelta(days=31), NOW - timedelta(days=29)
    async with auth_engine.begin() as conn:
        for i, (revoked, absolute) in enumerate(
            [
                (old, NOW + timedelta(days=1)),
                (recent, NOW + timedelta(days=1)),
                (None, old),
                (None, recent),
                (None, NOW),
            ]
        ):
            await conn.execute(
                text(
                    "insert into app.user_sessions (id, token_hash, user_id, idle_expires_at, absolute_expires_at,"
                    " revoked_at) values (gen_random_uuid(), :h, :u, :a, :a, :r)"
                ),
                {"h": bytes([i]), "u": uid, "a": absolute, "r": revoked},
            )
        for i, (consumed, expires) in enumerate([(old, NOW), (recent, NOW), (None, old), (None, recent), (None, NOW)]):
            await conn.execute(
                text(
                    "insert into app.auth_tokens (id, user_id, kind, token_hash, expires_at, consumed_at)"
                    " values (gen_random_uuid(), :u, 'invite', :h, :e, :c)"
                ),
                {"h": bytes([i]), "u": uid, "e": expires, "c": consumed},
            )
        for key, started in (("old", NOW - timedelta(hours=25)), ("new", NOW - timedelta(hours=23))):
            await conn.execute(
                text("insert into app.auth_throttle (bucket_key, window_started_at, attempts) values (:k, :s, 1)"),
                {"k": key, "s": started},
            )
    assert await maintenance.purge(auth_engine, NOW) == {"sessions": 2, "tokens": 2, "throttle": 1}
    assert (await row(auth_engine, "select count(*) from app.user_sessions"))[0] == 3
    assert (await row(auth_engine, "select count(*) from app.auth_tokens"))[0] == 3
    assert (await row(auth_engine, "select bucket_key from app.auth_throttle"))[0] == "new"


async def test_change_password_consumes_open_reset_tokens(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, s = await try_login(auth_engine)
    _, reset_token = await reset(auth_engine, "a@x.test")
    await service.change_password(auth_engine, uid, s.id, PASSWORD, NEW_PASSWORD, NOW)
    with pytest.raises(TokenInvalid):
        await service.confirm_reset(auth_engine, reset_token, "another-long-pass-9", NOW)
    assert (await row(auth_engine, "select count(*) from app.auth_tokens where consumed_at is null"))[0] == 0
    await failing(auth_engine)


async def test_wrong_current_password_counts_toward_lockout(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, s = await try_login(auth_engine)
    for i in range(1, 5):
        with pytest.raises(CurrentPasswordWrong) as caught:
            await service.change_password(auth_engine, uid, s.id, "wrong-password-here", NEW_PASSWORD, NOW)
        assert not caught.value.lockout_started
        assert (await cred(auth_engine, uid)).failed_login_count == i
    with pytest.raises(CurrentPasswordWrong) as caught:
        await service.change_password(auth_engine, uid, s.id, "wrong-password-here", NEW_PASSWORD, NOW)
    assert caught.value.lockout_started and caught.value.email == "a@x.test"
    c = await cred(auth_engine, uid)
    assert (c.failed_login_count, c.lockout_count, c.locked_until) == (0, 1, NOW + timedelta(minutes=15))
    # while locked even the right current password is refused; password unchanged
    with pytest.raises(CurrentPasswordWrong):
        await service.change_password(auth_engine, uid, s.id, PASSWORD, NEW_PASSWORD, NOW + timedelta(minutes=1))
    await service.change_password(auth_engine, uid, s.id, PASSWORD, NEW_PASSWORD, NOW + timedelta(minutes=15))


async def test_change_password_and_invite_do_not_clear_a_lockout(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, s = await try_login(auth_engine)
    async with auth_engine.begin() as conn:
        await conn.execute(
            text("update app.user_credentials set lockout_count = 2, failed_login_count = 3, locked_until = :t"),
            {"t": NOW - timedelta(minutes=1)},
        )
    await service.change_password(auth_engine, uid, s.id, PASSWORD, NEW_PASSWORD, NOW)
    c = await cred(auth_engine, uid)
    assert (c.lockout_count, c.failed_login_count, c.locked_until) == (2, 3, NOW - timedelta(minutes=1))
    assert await verify_password(c.password_hash, NEW_PASSWORD)


async def test_change_password_cannot_unlock_an_active_lockout(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, s = await try_login(auth_engine)
    until = NOW + timedelta(minutes=10)
    async with auth_engine.begin() as conn:
        await conn.execute(text("update app.user_credentials set lockout_count = 1, locked_until = :t"), {"t": until})
    with pytest.raises(CurrentPasswordWrong):
        await service.change_password(auth_engine, uid, s.id, PASSWORD, NEW_PASSWORD, NOW)
    assert (await cred(auth_engine, uid)).locked_until == until


async def test_only_hashes_are_stored(auth_engine, pw_hash):
    await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, s = await try_login(auth_engine)
    _, rt = await reset(auth_engine, "a@x.test")
    inv = await service.issue_invite(auth_engine, "b@x.test", created_by=None, now=NOW)
    for table, token in (("user_sessions", s.token), ("auth_tokens", rt), ("auth_tokens", tok(inv))):
        rows = (await row(auth_engine, f"select jsonb_agg(to_jsonb(t)) from app.{table} t"))[0]
        assert token not in str(rows)
        stored = await row(
            auth_engine,
            f"select count(*) from app.{table} where token_hash = :h",
            h=hashlib.sha256(token.encode()).digest(),
        )
        assert stored[0] == 1


async def test_old_password_fails_after_change_and_after_reset(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, s = await try_login(auth_engine)
    await service.change_password(auth_engine, uid, s.id, PASSWORD, NEW_PASSWORD, NOW)
    await failing(auth_engine, password=PASSWORD)
    _, token = await reset(auth_engine, "a@x.test")
    await service.confirm_reset(auth_engine, token, "third-long-secret-5", NOW)
    await failing(auth_engine, password=NEW_PASSWORD)
    await try_login(auth_engine, password="third-long-secret-5")


async def test_confirm_reset_refused_for_a_disabled_user(auth_engine, pw_hash):
    await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    _, token = await reset(auth_engine, "a@x.test")
    async with auth_engine.begin() as conn:
        await conn.execute(text("update app.users set status = 'disabled'"))
    with pytest.raises(TokenInvalid):
        await service.confirm_reset(auth_engine, token, NEW_PASSWORD, NOW)


async def test_purge_boundary_is_strictly_older_than_30_days(auth_engine, pw_hash):
    uid = await insert_user(auth_engine, email="a@x.test", password_hash=pw_hash)
    edge = NOW - timedelta(days=30)
    async with auth_engine.begin() as conn:
        for i, revoked in enumerate((edge, edge - timedelta(seconds=1))):
            await conn.execute(
                text(
                    "insert into app.user_sessions (id, token_hash, user_id, idle_expires_at, absolute_expires_at,"
                    " revoked_at) values (gen_random_uuid(), :h, :u, :a, :a, :r)"
                ),
                {"h": bytes([i]), "u": uid, "a": NOW + timedelta(days=1), "r": revoked},
            )
    assert (await maintenance.purge(auth_engine, NOW))["sessions"] == 1


@pytest.mark.parametrize("bad", ["", "   ", "nope", "a b@x.test", "a@@x.test", "@x.test", "a@"])
async def test_invalid_email_is_rejected_on_invite_and_grant(auth_engine, bad):
    with pytest.raises(service.InvalidEmail):
        await service.issue_invite(auth_engine, bad, created_by=None, now=NOW)
    with pytest.raises(service.InvalidEmail):
        await service.grant_platform_admin(auth_engine, bad, NOW)
    assert (await row(auth_engine, "select count(*) from app.users"))[0] == 0
