from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select

from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import ApiError
from kahiye.api.permissions import Principal
from kahiye.api.principal import needs
from kahiye.contracts.authapi import ApiKeyCreate, ApiKeyCreated, ApiKeyView
from kahiye.core.db import tenant_tx
from kahiye.core.models.tenancy import ApiKey
from kahiye.tenants import api_keys

Deps = Annotated[ApiDeps, Depends(api_deps)]
Writer = Annotated[Principal, Depends(needs("api_keys:write"))]
COLUMNS = (
    ApiKey.id,
    ApiKey.prefix,
    ApiKey.name,
    ApiKey.scopes,
    ApiKey.created_at,
    ApiKey.last_used_at,
    ApiKey.revoked_at,
)


def view(row: object) -> ApiKeyView:
    return ApiKeyView.model_validate(row, from_attributes=True)


async def list_keys(deps: Deps, caller: Annotated[Principal, Depends(needs("api_keys:read"))]) -> list[ApiKeyView]:
    async with tenant_tx(deps.db, caller.tenant_id) as conn:
        rows = await conn.execute(select(*COLUMNS).order_by(ApiKey.created_at.desc(), ApiKey.id))
        return [view(row) for row in rows]


async def create_key(body: ApiKeyCreate, response: Response, deps: Deps, caller: Writer) -> ApiKeyCreated:
    if unknown := sorted(set(body.scopes) - set(api_keys.SCOPES)):
        detail = [{"loc": ["body", "scopes"], "msg": f"unknown scopes: {', '.join(unknown)}", "type": "unknown_scope"}]
        raise ApiError(422, "validation_failed", "the request is invalid", detail)
    created_by = caller.actor.id if caller.actor.kind in ("user", "platform_admin") else None
    new = await api_keys.create_api_key(
        deps.db,
        caller.tenant_id,
        name=body.name,
        scopes=body.scopes,
        env=deps.settings.env,
        created_by=created_by,
        actor=caller.actor,
    )
    async with tenant_tx(deps.db, caller.tenant_id) as conn:
        row = (await conn.execute(select(*COLUMNS).where(ApiKey.id == new.key_id))).one()
    response.headers["Cache-Control"] = "no-store"
    return ApiKeyCreated(key=view(row), secret=new.token)


async def revoke_key(key_id: UUID, deps: Deps, caller: Writer) -> Response:
    async with tenant_tx(deps.db, caller.tenant_id) as conn:
        prefix = await conn.scalar(select(ApiKey.prefix).where(ApiKey.id == key_id))
    if prefix is None:
        raise ApiError(404, "not_found", "no such API key")
    await api_keys.revoke_api_key(deps.db, prefix, caller.actor)
    return Response(status_code=204)


def mount(router: APIRouter) -> None:
    router.add_api_route("/api-keys", list_keys, methods=["GET"])
    router.add_api_route("/api-keys", create_key, methods=["POST"], status_code=201)
    router.add_api_route("/api-keys/{key_id}", revoke_key, methods=["DELETE"], status_code=204)
