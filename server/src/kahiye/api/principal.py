from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Request
from sqlalchemy import select, text

from kahiye.api.auth import authenticate
from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import ApiError
from kahiye.api.permissions import ROLE_PERMISSIONS, Permission, Principal, Role, require
from kahiye.api.session import (
    SessionUser,
    check_csrf,
    current_user,
    has_session_cookie,
    optional_user,
    signed_out,
)
from kahiye.core.audit import Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.models.tenancy import Tenant


def parse_tenant(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


async def member_role(deps: ApiDeps, user_id: UUID, tenant_id: UUID) -> Role | None:
    async with deps.db.connect() as conn:
        role = await conn.scalar(
            text("SELECT role FROM platform.user_memberships(:uid) WHERE tenant_id = :tid"),
            {"uid": user_id, "tid": tenant_id},
        )
    return role


async def session_principal(request: Request, deps: ApiDeps, user: SessionUser, raw_tenant: str | None) -> Principal:
    if raw_tenant is None or (tenant_id := parse_tenant(raw_tenant)) is None:
        raise ApiError(400, "tenant_required", "X-Kahiye-Tenant must carry the id of the tenant to act in")
    role = await member_role(deps, user.user_id, tenant_id)
    if role is None and not user.is_platform_admin:
        raise ApiError(403, "not_a_member", "you are not a member of this tenant")
    as_admin = user.is_platform_admin
    acting: Role = "owner" if as_admin or role is None else role
    actor = Actor("platform_admin" if as_admin else "user", user.user_id, user.ip)
    async with tenant_tx(deps.db, tenant_id) as conn:
        status = await conn.scalar(select(Tenant.status))
        if status is None:
            raise ApiError(404, "tenant_not_found", "no such tenant")
        if as_admin:
            await write_audit(
                conn,
                tenant_id,
                actor,
                "platform_admin.access",
                "tenant",
                str(tenant_id),
                after={"method": request.method, "path": request.url.path},
            )
    return Principal(tenant_id, actor, ROLE_PERMISSIONS[acting], acting, status)


async def principal(
    request: Request,
    deps: Annotated[ApiDeps, Depends(api_deps)],
    user: Annotated[SessionUser | None, Depends(optional_user)],
    authorization: Annotated[str | None, Header()] = None,
    x_kahiye_tenant: Annotated[str | None, Header()] = None,
) -> Principal:
    if user is not None:
        check_csrf(request, deps, user)
        return await session_principal(request, deps, user, x_kahiye_tenant)
    if authorization is None and has_session_cookie(request, deps):
        raise signed_out()
    key = await authenticate(deps.db, authorization)
    if x_kahiye_tenant is not None and parse_tenant(x_kahiye_tenant) != key.tenant_id:
        raise ApiError(403, "tenant_mismatch", "X-Kahiye-Tenant does not match this API key's tenant")
    return key


Caller = Annotated[Principal, Depends(principal)]
User = Annotated[SessionUser, Depends(current_user)]


def needs(permission: Permission) -> Callable[[Principal], Awaitable[Principal]]:
    async def check(caller: Caller) -> Principal:
        require(caller, permission)
        return caller

    return check
