import hashlib
import hmac

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.api.errors import ApiError
from kahiye.api.permissions import SCOPE_PERMISSIONS, Permission, Principal
from kahiye.core.audit import Actor
from kahiye.core.db import tenant_tx
from kahiye.core.models.tenancy import ApiKey, Tenant
from kahiye.tenants.api_keys import parse_token

UNAUTHENTICATED = "a valid API key is required: Authorization: Bearer <key>"


async def authenticate(db: AsyncEngine, authorization: str | None) -> Principal:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.casefold() != "bearer" or (parsed := parse_token(token.strip())) is None:
        raise ApiError(401, "unauthenticated", UNAUTHENTICATED)
    prefix, secret = parsed
    async with db.begin() as conn:
        resolved = await conn.execute(
            text("SELECT tenant_id, key_id, secret_hash, scopes, revoked_at FROM platform.resolve_api_key(:prefix)"),
            {"prefix": prefix},
        )
        key = resolved.one_or_none()
    digest = hashlib.sha256(secret.encode()).digest()
    if key is None or key.revoked_at is not None or not hmac.compare_digest(key.secret_hash, digest):
        raise ApiError(401, "unauthenticated", UNAUTHENTICATED)
    async with tenant_tx(db, key.tenant_id) as conn:
        await conn.execute(update(ApiKey).where(ApiKey.id == key.key_id).values(last_used_at=func.now()))
        status = await conn.scalar(select(Tenant.status))
    permissions: frozenset[Permission] = frozenset().union(*(SCOPE_PERMISSIONS.get(s, frozenset()) for s in key.scopes))
    return Principal(key.tenant_id, Actor("api_key", key.key_id), permissions, None, status or "active")
