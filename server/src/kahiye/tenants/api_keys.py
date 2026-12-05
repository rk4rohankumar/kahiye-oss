import hashlib
import re
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.core.audit import SYSTEM, Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.tenancy import API_KEY_SCOPES, ApiKey
from kahiye.core.settings import Env

SCOPES = API_KEY_SCOPES
TOKEN = re.compile(r"kh_(?:live|test)_([0-9a-f]{12})_([A-Za-z0-9_-]+)")


@dataclass(frozen=True)
class NewApiKey:
    key_id: UUID
    prefix: str
    token: str


def token_prefix(env: Env) -> str:
    return "kh_live_" if env == "prod" else "kh_test_"


def parse_token(token: str) -> tuple[str, str] | None:
    match = TOKEN.fullmatch(token)
    return (match[1], match[2]) if match else None


async def create_api_key(
    engine: AsyncEngine,
    tenant_id: UUID,
    *,
    name: str,
    scopes: Sequence[str],
    env: Env,
    created_by: UUID | None = None,
    actor: Actor = SYSTEM,
) -> NewApiKey:
    if not scopes:
        raise ValueError("at least one scope is required")
    if unknown := sorted(set(scopes) - set(SCOPES)):
        raise ValueError(f"unknown scopes: {', '.join(unknown)}")
    key_id, prefix, secret = new_id(), secrets.token_hex(6), secrets.token_urlsafe(32)
    async with tenant_tx(engine, tenant_id) as conn:
        await conn.execute(
            insert(ApiKey).values(
                id=key_id,
                tenant_id=tenant_id,
                prefix=prefix,
                secret_hash=hashlib.sha256(secret.encode()).digest(),
                name=name,
                scopes=list(scopes),
                created_by=created_by,
            )
        )
        await write_audit(
            conn,
            tenant_id,
            actor,
            "api_key.created",
            "api_key",
            str(key_id),
            after={"prefix": prefix, "name": name, "scopes": list(scopes)},
        )
    return NewApiKey(key_id=key_id, prefix=prefix, token=f"{token_prefix(env)}{prefix}_{secret}")


async def revoke_api_key(engine: AsyncEngine, prefix: str, actor: Actor = SYSTEM) -> bool:
    async with engine.connect() as conn:
        tenant_id = await conn.scalar(
            text("SELECT tenant_id FROM platform.resolve_api_key(:prefix)"), {"prefix": prefix}
        )
    if tenant_id is None:
        return False
    async with tenant_tx(engine, tenant_id) as conn:
        revoked = await conn.scalar(
            update(ApiKey)
            .where(ApiKey.prefix == prefix, ApiKey.revoked_at.is_(None))
            .values(revoked_at=func.now())
            .returning(ApiKey.id)
        )
        if revoked is not None:
            await write_audit(conn, tenant_id, actor, "api_key.revoked", "api_key", str(revoked))
    return True


async def has_active_key(engine: AsyncEngine, tenant_id: UUID) -> bool:
    async with tenant_tx(engine, tenant_id) as conn:
        return await conn.scalar(select(ApiKey.id).where(ApiKey.revoked_at.is_(None)).limit(1)) is not None
