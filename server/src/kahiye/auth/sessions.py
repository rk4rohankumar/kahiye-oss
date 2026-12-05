from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.auth.tokens import new_token, token_hash
from kahiye.core.ids import new_id

IDLE = timedelta(hours=12)
ABSOLUTE = timedelta(days=7)
SEEN_REFRESH = timedelta(minutes=5)


@dataclass
class NewSession:
    id: UUID
    token: str
    absolute_expires_at: datetime


@dataclass
class SessionInfo:
    id: UUID
    user_id: UUID
    email: str
    display_name: str | None
    is_platform_admin: bool
    last_seen_at: datetime
    created_at: datetime
    ip: str | None
    user_agent: str | None


_COLUMNS = """s.id, s.user_id, u.email, u.display_name, u.is_platform_admin, s.last_seen_at, s.created_at,
    host(s.ip) AS ip, s.user_agent"""
_LIVE = """s.revoked_at IS NULL AND s.idle_expires_at > :now AND s.absolute_expires_at > :now
    AND u.status = 'active'"""


def _info(row: Any) -> SessionInfo:
    return SessionInfo(
        id=row.id,
        user_id=row.user_id,
        email=row.email,
        display_name=row.display_name,
        is_platform_admin=row.is_platform_admin,
        last_seen_at=row.last_seen_at,
        created_at=row.created_at,
        ip=row.ip,
        user_agent=row.user_agent,
    )


async def create_session(
    conn: AsyncConnection, user_id: UUID, *, ip: str | None, user_agent: str | None, now: datetime
) -> NewSession:
    session_id, token = new_id(), new_token()
    absolute = now + ABSOLUTE
    await conn.execute(
        text(
            """INSERT INTO app.user_sessions
               (id, token_hash, user_id, last_seen_at, idle_expires_at, absolute_expires_at, ip, user_agent)
               VALUES (:id, :th, :uid, :now, :idle, :abs, CAST(:ip AS inet), :ua)"""
        ),
        {
            "id": session_id,
            "th": token_hash(token),
            "uid": user_id,
            "now": now,
            "idle": now + IDLE,
            "abs": absolute,
            "ip": ip,
            "ua": user_agent,
        },
    )
    return NewSession(session_id, token, absolute)


async def validate(auth_db: AsyncEngine, token: str, now: datetime) -> SessionInfo | None:
    async with auth_db.begin() as conn:
        row = (
            await conn.execute(
                text(
                    f"""SELECT {_COLUMNS} FROM app.user_sessions s JOIN app.users u ON u.id = s.user_id
                        WHERE s.token_hash = :th AND {_LIVE}"""
                ),
                {"th": token_hash(token), "now": now},
            )
        ).one_or_none()
        if row is None:
            return None
        if now - row.last_seen_at >= SEEN_REFRESH:
            await conn.execute(
                text(
                    "UPDATE app.user_sessions SET last_seen_at = :now, idle_expires_at = :idle, updated_at = now() "
                    "WHERE id = :id"
                ),
                {"now": now, "idle": now + IDLE, "id": row.id},
            )
            return SessionInfo(**{**_info(row).__dict__, "last_seen_at": now})
        return _info(row)


async def list_sessions(auth_db: AsyncEngine, user_id: UUID, now: datetime) -> list[SessionInfo]:
    async with auth_db.connect() as conn:
        rows = await conn.execute(
            text(
                f"""SELECT {_COLUMNS} FROM app.user_sessions s JOIN app.users u ON u.id = s.user_id
                    WHERE s.user_id = :uid AND {_LIVE} ORDER BY s.created_at DESC, s.id DESC"""
            ),
            {"uid": user_id, "now": now},
        )
        return [_info(row) for row in rows]


async def revoke(auth_db: AsyncEngine, user_id: UUID, session_id: UUID, reason: str, now: datetime) -> bool:
    async with auth_db.begin() as conn:
        result = await conn.execute(
            text(
                "UPDATE app.user_sessions SET revoked_at = :now, revoked_reason = :reason, updated_at = now() "
                "WHERE id = :id AND user_id = :uid AND revoked_at IS NULL"
            ),
            {"now": now, "reason": reason, "id": session_id, "uid": user_id},
        )
    return result.rowcount > 0


async def revoke_token(auth_db: AsyncEngine, token: str, reason: str, now: datetime) -> None:
    async with auth_db.begin() as conn:
        await conn.execute(
            text(
                "UPDATE app.user_sessions SET revoked_at = :now, revoked_reason = :reason, updated_at = now() "
                "WHERE token_hash = :th AND revoked_at IS NULL"
            ),
            {"now": now, "reason": reason, "th": token_hash(token)},
        )


async def revoke_all(
    conn: AsyncConnection, user_id: UUID, reason: str, now: datetime, *, keep: UUID | None = None
) -> int:
    result = await conn.execute(
        text(
            "UPDATE app.user_sessions SET revoked_at = :now, revoked_reason = :reason, updated_at = now() "
            "WHERE user_id = :uid AND revoked_at IS NULL AND (CAST(:keep AS uuid) IS NULL OR id <> :keep)"
        ),
        {"now": now, "reason": reason, "uid": user_id, "keep": keep},
    )
    return result.rowcount
