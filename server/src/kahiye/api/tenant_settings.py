from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import ApiError
from kahiye.api.permissions import Principal
from kahiye.api.principal import needs
from kahiye.core.db import tenant_tx
from kahiye.core.models.tenancy import Tenant
from kahiye.core.platform_settings import load_platform_settings
from kahiye.tenants import tenant_settings
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.tenant_settings import IST, TenantSettingsPatch, floor_applies

Deps = Annotated[ApiDeps, Depends(api_deps)]


class RetentionFloor(BaseModel):
    model_config = ConfigDict(serialize_by_alias=True)

    from_: date = Field(serialization_alias="from")
    days: int
    applies: bool


class TenantSettingsView(BaseModel):
    settings: TenantSettings
    legal_name: str
    timezone: str
    default_locale: str
    retention_floor: RetentionFloor


async def read_view(deps: ApiDeps, caller: Principal, settings: TenantSettings | None = None) -> TenantSettingsView:
    async with tenant_tx(deps.db, caller.tenant_id) as conn:
        row = (
            await conn.execute(select(Tenant.legal_name, Tenant.timezone, Tenant.default_locale, Tenant.settings))
        ).one()
        platform = await load_platform_settings(conn)
    today = deps.clock().astimezone(IST).date()
    return TenantSettingsView(
        settings=settings or TenantSettings.model_validate(row.settings),
        legal_name=row.legal_name,
        timezone=row.timezone,
        default_locale=row.default_locale,
        retention_floor=RetentionFloor(
            from_=platform.retention_floor_from,
            days=platform.retention_floor_days,
            applies=floor_applies(platform.retention_floor_from, today),
        ),
    )


async def get_settings(deps: Deps, caller: Annotated[Principal, Depends(needs("config:read"))]) -> TenantSettingsView:
    return await read_view(deps, caller)


async def patch_settings(
    body: TenantSettingsPatch, deps: Deps, caller: Annotated[Principal, Depends(needs("settings:write"))]
) -> TenantSettingsView:
    try:
        updated = await tenant_settings.update_settings(
            deps.db, deps.jobs, deps.settings, caller.tenant_id, body, caller.actor, deps.clock()
        )
    except tenant_settings.RetentionBelowFloor as err:
        detail = [
            {
                "loc": ["body", "retention", name],
                "msg": f"must be at least {err.floor_days} days unless counsel's attestation is recorded",
                "type": "retention_below_floor",
            }
            for name in err.fields
        ]
        raise ApiError(422, "retention_below_floor", "retention is below the legal floor", detail) from err
    except tenant_settings.FallbackInUse as err:
        detail = [
            {
                "loc": ["body", "fallback_e164"],
                "msg": "a number takes inbound calls; turn it off first",
                "type": "fallback_in_use",
            }
        ]
        raise ApiError(422, "fallback_in_use", "the fallback number is in use by an inbound number", detail) from err
    return await read_view(deps, caller, updated)


def mount(router: APIRouter) -> None:
    router.add_api_route("/tenant/settings", get_settings, methods=["GET"])
    router.add_api_route("/tenant/settings", patch_settings, methods=["PATCH"])
