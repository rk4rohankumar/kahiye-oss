from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import ApiError
from kahiye.api.members import invalid_email, invite_mail, view
from kahiye.api.principal import User
from kahiye.api.session import SessionUser
from kahiye.auth import service
from kahiye.contracts.authapi import TenantCreate, TenantCreated, TenantPatch, TenantView
from kahiye.core.audit import Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.models.tenancy import Tenant
from kahiye.tenants import members
from kahiye.tenants.service import TenantExists, TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings

Deps = Annotated[ApiDeps, Depends(api_deps)]


def platform_admin(user: User) -> SessionUser:
    if not user.is_platform_admin:
        raise ApiError(403, "platform_admin_required", "only a platform admin can do this")
    return user


Admin = Annotated[SessionUser, Depends(platform_admin)]


def tenant_view(row: object) -> TenantView:
    return TenantView(
        id=row.id,  # type: ignore[attr-defined]
        slug=row.slug,  # type: ignore[attr-defined]
        legal_name=row.legal_name,  # type: ignore[attr-defined]
        status=row.status,  # type: ignore[attr-defined]
        personal_data_enabled=bool(row.settings.get("personal_data_enabled", False)),  # type: ignore[attr-defined]
    )


async def list_tenants(deps: Deps, admin: Admin) -> list[TenantView]:
    async with deps.db.connect() as conn:
        ids = (await conn.execute(text("SELECT * FROM platform.list_tenants()"))).scalars().all()
    views: list[TenantView] = []
    for tenant_id in ids:
        async with tenant_tx(deps.db, tenant_id) as conn:
            if (row := (await conn.execute(select(Tenant))).one_or_none()) is not None:
                views.append(tenant_view(row))
    return sorted(views, key=lambda v: v.slug)


async def create(body: TenantCreate, deps: Deps, admin: Admin) -> TenantCreated:
    actor = Actor("platform_admin", admin.user_id, admin.ip)
    try:
        owner_email = service.checked_email(body.owner_email)
    except service.InvalidEmail as err:
        raise invalid_email() from err
    issued: list[service.InviteIssued] = []

    async def invite_owner(conn: AsyncConnection, ids: TenantIds) -> None:
        owner = await service.issue_invite(deps.auth_db, owner_email, created_by=admin.user_id, now=deps.clock())
        await members.insert_membership(conn, ids.tenant_id, owner.user.id, "owner", actor)
        issued.append(owner)

    try:
        ids = await create_tenant(
            deps.db,
            slug=body.slug,
            legal_name=body.legal_name,
            sector=body.sector,
            timezone=body.timezone,
            default_locale=body.default_locale,
            internal=False,
            tenant_settings=TenantSettings(),
            actor=actor,
            then=invite_owner,
        )
    except TenantExists as err:
        raise ApiError(409, "slug_taken", f"the slug {body.slug} is taken") from err
    [invited] = issued
    owner = await members.get_member(deps.db, ids.tenant_id, invited.user.id)
    assert owner is not None
    sent = await invite_mail(deps, owner, invited.token, body.legal_name)
    return TenantCreated(
        id=ids.tenant_id,
        slug=body.slug,
        legal_name=body.legal_name,
        status="active",
        personal_data_enabled=False,
        owner=view(owner),
        email_sent=sent,
    )


async def patch(tenant_id: UUID, body: TenantPatch, deps: Deps, admin: Admin) -> TenantView:
    actor = Actor("platform_admin", admin.user_id, admin.ip)
    async with tenant_tx(deps.db, tenant_id) as conn:
        row = (await conn.execute(select(Tenant).with_for_update())).one_or_none()
        if row is None:
            raise ApiError(404, "tenant_not_found", "no such tenant")
        values: dict[str, object] = {}
        settings = dict(row.settings)
        if body.status is not None and body.status != row.status:
            values["status"] = body.status
            await write_audit(
                conn,
                tenant_id,
                actor,
                "tenant.status_changed",
                "tenant",
                str(tenant_id),
                before={"status": row.status},
                after={"status": body.status},
            )
        current = bool(settings.get("personal_data_enabled", False))
        if body.personal_data_enabled is not None and body.personal_data_enabled != current:
            values["settings"] = settings | {"personal_data_enabled": body.personal_data_enabled}
            await write_audit(
                conn,
                tenant_id,
                actor,
                "tenant.personal_data_changed",
                "tenant",
                str(tenant_id),
                before={"personal_data_enabled": current},
                after={"personal_data_enabled": body.personal_data_enabled},
            )
        if values:
            await conn.execute(update(Tenant).values(**values))
        row = (await conn.execute(select(Tenant))).one()
    return tenant_view(row)


def mount(router: APIRouter) -> None:
    router.add_api_route("/platform/tenants", list_tenants, methods=["GET"])
    router.add_api_route("/platform/tenants", create, methods=["POST"], status_code=201)
    router.add_api_route("/platform/tenants/{tenant_id}", patch, methods=["PATCH"])
