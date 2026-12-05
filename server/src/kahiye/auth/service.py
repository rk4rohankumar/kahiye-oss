import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.auth.lockout import LOCK_AFTER, lockout_duration
from kahiye.auth.passwords import DUMMY_HASH, check_policy, hash_password, needs_rehash, verify_password
from kahiye.auth.sessions import NewSession, create_session, revoke_all
from kahiye.auth.tokens import new_token, token_hash
from kahiye.core.ids import new_id

INVITE_TTL = timedelta(hours=72)
RESET_TTL = timedelta(minutes=30)

_EMAIL_SHAPE = re.compile(r"[^@\s]+@[^@\s]+")
_USER_COLUMNS = "id, email, display_name, status, is_platform_admin"


def normalise_email(raw: str) -> str:
    return raw.strip().lower()


def checked_email(raw: str) -> str:
    email = normalise_email(raw)
    if not _EMAIL_SHAPE.fullmatch(email):
        raise InvalidEmail
    return email


@dataclass
class UserInfo:
    id: UUID
    email: str
    display_name: str | None
    status: str
    is_platform_admin: bool


@dataclass
class InviteIssued:
    user: UserInfo
    token: str | None


class LoginFailed(Exception):
    def __init__(
        self, *, lockout_started: bool = False, email: str | None = None, locked_until: datetime | None = None
    ) -> None:
        super().__init__("invalid email or password")
        self.lockout_started = lockout_started
        self.email = email
        self.locked_until = locked_until


class TokenInvalid(Exception):
    pass


class InvalidEmail(ValueError):
    pass


class CurrentPasswordWrong(Exception):
    def __init__(
        self, *, lockout_started: bool = False, email: str | None = None, locked_until: datetime | None = None
    ) -> None:
        super().__init__("current password is wrong")
        self.lockout_started = lockout_started
        self.email = email
        self.locked_until = locked_until


def _user(row: Any) -> UserInfo:
    return UserInfo(row.id, row.email, row.display_name, row.status, row.is_platform_admin)


async def get_user(auth_db: AsyncEngine, user_id: UUID) -> UserInfo | None:
    async with auth_db.connect() as conn:
        row = (
            await conn.execute(text(f"SELECT {_USER_COLUMNS} FROM app.users WHERE id = :id"), {"id": user_id})
        ).one_or_none()
    return _user(row) if row else None


async def login(
    auth_db: AsyncEngine, email: str, password: str, *, ip: str | None, user_agent: str | None, now: datetime
) -> tuple[UserInfo, NewSession]:
    email = normalise_email(email)
    lockout_started = False
    locked_until: datetime | None = None
    async with auth_db.begin() as conn:
        row = (
            await conn.execute(
                text(
                    """SELECT u.id, u.email, u.display_name, u.status, u.is_platform_admin, c.password_hash,
                              c.failed_login_count, c.lockout_count, c.locked_until
                       FROM app.users u JOIN app.user_credentials c ON c.user_id = u.id
                       WHERE u.email = :email FOR UPDATE OF c"""
                ),
                {"email": email},
            )
        ).one_or_none()
        ok = await verify_password(row.password_hash if row else DUMMY_HASH, password)
        if row is not None and row.status == "active" and not (row.locked_until and row.locked_until > now):
            if ok:
                user = _user(row)
                new_hash = await hash_password(password) if needs_rehash(row.password_hash) else row.password_hash
                await conn.execute(
                    text(
                        "UPDATE app.user_credentials SET failed_login_count = 0, password_hash = :h, "
                        "updated_at = now() WHERE user_id = :id"
                    ),
                    {"h": new_hash, "id": user.id},
                )
                await conn.execute(
                    text("UPDATE app.users SET last_login_at = :now, updated_at = now() WHERE id = :id"),
                    {"now": now, "id": user.id},
                )
                return user, await create_session(conn, user.id, ip=ip, user_agent=user_agent, now=now)
            failed = row.failed_login_count + 1
            if failed >= LOCK_AFTER:
                lockouts = row.lockout_count + 1
                lockout_started = True
                locked_until = now + lockout_duration(lockouts)
                await conn.execute(
                    text(
                        "UPDATE app.user_credentials SET failed_login_count = 0, lockout_count = :n, "
                        "locked_until = :until, updated_at = now() WHERE user_id = :id"
                    ),
                    {"n": lockouts, "until": locked_until, "id": row.id},
                )
            else:
                await conn.execute(
                    text(
                        "UPDATE app.user_credentials SET failed_login_count = :n, updated_at = now() "
                        "WHERE user_id = :id"
                    ),
                    {"n": failed, "id": row.id},
                )
    raise LoginFailed(
        lockout_started=lockout_started, email=email if lockout_started else None, locked_until=locked_until
    )


async def _consume_open_tokens(conn: AsyncConnection, user_id: UUID, kind: str, now: datetime) -> None:
    await conn.execute(
        text(
            "UPDATE app.auth_tokens SET consumed_at = :now, updated_at = now() "
            "WHERE user_id = :uid AND kind = :kind AND consumed_at IS NULL"
        ),
        {"now": now, "uid": user_id, "kind": kind},
    )


async def _issue_token(
    conn: AsyncConnection, user_id: UUID, kind: str, ttl: timedelta, created_by: UUID | None, now: datetime
) -> str:
    token = new_token()
    await conn.execute(
        text(
            "INSERT INTO app.auth_tokens (id, user_id, kind, token_hash, expires_at, created_by) "
            "VALUES (:id, :uid, :kind, :th, :exp, :by)"
        ),
        {"id": new_id(), "uid": user_id, "kind": kind, "th": token_hash(token), "exp": now + ttl, "by": created_by},
    )
    return token


async def _invite(
    conn: AsyncConnection, email: str, created_by: UUID | None, now: datetime, *, platform_admin: bool = False
) -> InviteIssued:
    if not _EMAIL_SHAPE.fullmatch(email) or email != email.lower().strip(" "):
        raise InvalidEmail
    await conn.execute(
        text("INSERT INTO app.users (id, email) VALUES (:id, :email) ON CONFLICT (email) DO NOTHING"),
        {"id": new_id(), "email": email},
    )
    row = (
        await conn.execute(text(f"SELECT {_USER_COLUMNS} FROM app.users WHERE email = :e FOR UPDATE"), {"e": email})
    ).one()
    if platform_admin and not row.is_platform_admin:
        await conn.execute(
            text("UPDATE app.users SET is_platform_admin = true, updated_at = now() WHERE id = :id"), {"id": row.id}
        )
        row = (await conn.execute(text(f"SELECT {_USER_COLUMNS} FROM app.users WHERE id = :id"), {"id": row.id})).one()
    user = _user(row)
    if user.status != "invited":
        return InviteIssued(user, None)
    await conn.execute(
        text("DELETE FROM app.auth_tokens WHERE user_id = :uid AND kind = 'invite' AND consumed_at IS NULL"),
        {"uid": user.id},
    )
    return InviteIssued(user, await _issue_token(conn, user.id, "invite", INVITE_TTL, created_by, now))


async def issue_invite(auth_db: AsyncEngine, email: str, *, created_by: UUID | None, now: datetime) -> InviteIssued:
    async with auth_db.begin() as conn:
        return await _invite(conn, normalise_email(email), created_by, now)


async def grant_platform_admin(auth_db: AsyncEngine, email: str, now: datetime) -> InviteIssued:
    async with auth_db.begin() as conn:
        return await _invite(conn, normalise_email(email), None, now, platform_admin=True)


async def _open_token(conn: AsyncConnection, token: str, kind: str, now: datetime) -> Any:
    row = (
        await conn.execute(
            text(
                """SELECT t.id AS token_id, u.id, u.email, u.display_name, u.status, u.is_platform_admin
                    FROM app.auth_tokens t JOIN app.users u ON u.id = t.user_id
                    WHERE t.token_hash = :th AND t.kind = :kind AND t.consumed_at IS NULL AND t.expires_at > :now
                    FOR UPDATE OF t, u"""
            ),
            {"th": token_hash(token), "kind": kind, "now": now},
        )
    ).one_or_none()
    if row is None:
        raise TokenInvalid
    return row


async def _consume(conn: AsyncConnection, token_id: UUID, now: datetime) -> None:
    await conn.execute(
        text("UPDATE app.auth_tokens SET consumed_at = :now, updated_at = now() WHERE id = :id"),
        {"now": now, "id": token_id},
    )


_SET_PASSWORD = text(
    """INSERT INTO app.user_credentials (user_id, password_hash, password_changed_at)
       VALUES (:uid, :h, :now)
       ON CONFLICT (user_id) DO UPDATE SET password_hash = :h, password_changed_at = :now, updated_at = now()"""
)
_CLEAR_LOCKOUT = text(
    "UPDATE app.user_credentials SET failed_login_count = 0, lockout_count = 0, locked_until = NULL, "
    "updated_at = now() WHERE user_id = :uid"
)


async def accept_invite(
    auth_db: AsyncEngine,
    token: str,
    password: str,
    display_name: str,
    *,
    ip: str | None,
    user_agent: str | None,
    now: datetime,
) -> tuple[UserInfo, NewSession]:
    async with auth_db.begin() as conn:
        row = await _open_token(conn, token, "invite", now)
        if row.status != "invited":
            raise TokenInvalid
        check_policy(password, row.email)
        await conn.execute(_SET_PASSWORD, {"uid": row.id, "h": await hash_password(password), "now": now})
        await conn.execute(
            text(
                "UPDATE app.users SET status = 'active', display_name = :dn, last_login_at = :now, "
                "updated_at = now() WHERE id = :id"
            ),
            {"dn": display_name.strip(), "now": now, "id": row.id},
        )
        await _consume(conn, row.token_id, now)
        user = _user(row)
        user.status, user.display_name = "active", display_name.strip()
        return user, await create_session(conn, user.id, ip=ip, user_agent=user_agent, now=now)


async def request_reset(auth_db: AsyncEngine, email: str, now: datetime) -> tuple[UserInfo, str] | None:
    async with auth_db.begin() as conn:
        row = (
            await conn.execute(
                text(f"SELECT {_USER_COLUMNS} FROM app.users WHERE email = :e AND status = 'active' FOR UPDATE"),
                {"e": normalise_email(email)},
            )
        ).one_or_none()
        if row is None:
            return None
        await _consume_open_tokens(conn, row.id, "password_reset", now)
        return _user(row), await _issue_token(conn, row.id, "password_reset", RESET_TTL, None, now)


async def confirm_reset(auth_db: AsyncEngine, token: str, new_password: str, now: datetime) -> UserInfo:
    async with auth_db.begin() as conn:
        row = await _open_token(conn, token, "password_reset", now)
        if row.status != "active":
            raise TokenInvalid
        check_policy(new_password, row.email)
        await conn.execute(_SET_PASSWORD, {"uid": row.id, "h": await hash_password(new_password), "now": now})
        await conn.execute(_CLEAR_LOCKOUT, {"uid": row.id})
        await _consume_open_tokens(conn, row.id, "password_reset", now)
        await revoke_all(conn, row.id, "password_reset", now)
        return _user(row)


async def change_password(
    auth_db: AsyncEngine, user_id: UUID, session_id: UUID, current: str, new: str, now: datetime
) -> UserInfo:
    lockout_started = False
    email: str | None = None
    locked_until: datetime | None = None
    async with auth_db.begin() as conn:
        row = (
            await conn.execute(
                text(
                    """SELECT u.id, u.email, u.display_name, u.status, u.is_platform_admin, c.password_hash,
                              c.failed_login_count, c.lockout_count, c.locked_until
                       FROM app.users u JOIN app.user_credentials c ON c.user_id = u.id
                       WHERE u.id = :id AND u.status = 'active' FOR UPDATE OF c"""
                ),
                {"id": user_id},
            )
        ).one_or_none()
        if row is None:
            raise CurrentPasswordWrong
        ok = await verify_password(row.password_hash, current)
        locked = row.locked_until is not None and row.locked_until > now
        if ok and not locked:
            check_policy(new, row.email)
            await conn.execute(_SET_PASSWORD, {"uid": user_id, "h": await hash_password(new), "now": now})
            await _consume_open_tokens(conn, user_id, "password_reset", now)
            await revoke_all(conn, user_id, "password_changed", now, keep=session_id)
            return _user(row)
        if not locked:
            failed = row.failed_login_count + 1
            if failed >= LOCK_AFTER:
                lockouts = row.lockout_count + 1
                lockout_started, email = True, row.email
                locked_until = now + lockout_duration(lockouts)
                await conn.execute(
                    text(
                        "UPDATE app.user_credentials SET failed_login_count = 0, lockout_count = :n, "
                        "locked_until = :until, updated_at = now() WHERE user_id = :id"
                    ),
                    {"n": lockouts, "until": locked_until, "id": user_id},
                )
            else:
                await conn.execute(
                    text(
                        "UPDATE app.user_credentials SET failed_login_count = :n, updated_at = now() "
                        "WHERE user_id = :id"
                    ),
                    {"n": failed, "id": user_id},
                )
    raise CurrentPasswordWrong(lockout_started=lockout_started, email=email, locked_until=locked_until)
