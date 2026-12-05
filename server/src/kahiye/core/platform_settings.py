from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.contracts import TurnProfileRef
from kahiye.core.models.platform import PlatformSettingsRow, TurnProfileRow
from kahiye.core.settings import Host

Adr = Annotated[str, StringConstraints(pattern=r"^\d{4}$")]
SETTABLE = frozenset(
    {
        "a2p_enforce_from",
        "retention_floor_from",
        "retention_floor_days",
        "platform_dnc_enabled",
        "engine_default_cap",
        "carrier_limits",
        "sonnet5_live_thinking",
        "default_turn_profile",
        "rate_card",
    }
)


class PlatformData(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CarrierLimit(PlatformData):
    max_concurrent: int
    cps: int
    inbound_headroom: int


class AllowlistEntry(PlatformData):
    host: Host
    adr: Adr


class PlatformSettings(PlatformData):
    a2p_enforce_from: date
    retention_floor_from: date
    retention_floor_days: int
    platform_dnc_enabled: bool
    media_endpoint_allowlist: list[AllowlistEntry]
    engine_default_cap: int = Field(ge=1)
    carrier_limits: dict[str, CarrierLimit]
    sonnet5_live_thinking: Literal["disabled", "adaptive_low"]
    default_turn_profile: TurnProfileRef
    rate_card: dict[str, Any]
    updated_by: str | None


class PlatformSettingsRefused(Exception):
    pass


async def load_platform_settings(conn: AsyncConnection, *, for_update: bool = False) -> PlatformSettings:
    query = select(*(PlatformSettingsRow.__table__.c[name] for name in PlatformSettings.model_fields))
    row = (await conn.execute(query.with_for_update() if for_update else query)).mappings().one()
    return PlatformSettings.model_validate(dict(row))


async def _save(
    conn: AsyncConnection, current: PlatformSettings, key: str, value: Any, updated_by: str
) -> PlatformSettings:
    merged = PlatformSettings.model_validate(current.model_dump() | {key: value, "updated_by": updated_by})
    await conn.execute(update(PlatformSettingsRow).values({key: merged.model_dump()[key], "updated_by": updated_by}))
    return merged


async def set_platform_setting(engine: AsyncEngine, key: str, value: Any, *, updated_by: str) -> PlatformSettings:
    if key == "media_endpoint_allowlist":
        raise PlatformSettingsRefused(
            "media_endpoint_allowlist is not settable; change it with `kahiye platform-settings allowlist add|remove`"
        )
    if key not in SETTABLE:
        raise PlatformSettingsRefused(f"{key} is not settable; settable keys: {', '.join(sorted(SETTABLE))}")
    async with engine.begin() as conn:
        current = await load_platform_settings(conn, for_update=True)
        if key == "default_turn_profile":
            ref = TurnProfileRef.model_validate(value)
            status = await conn.scalar(
                select(TurnProfileRow.status).where(
                    TurnProfileRow.name == ref.name, TurnProfileRow.version == ref.version
                )
            )
            if status != "active":
                raise PlatformSettingsRefused(
                    f"default_turn_profile: {ref.name} v{ref.version} is not an active turn profile"
                )
        return await _save(conn, current, key, value, updated_by)


async def allowlist_add(engine: AsyncEngine, host: str, adr: str, *, updated_by: str) -> PlatformSettings:
    entry = AllowlistEntry(host=host.lower(), adr=adr)
    async with engine.begin() as conn:
        current = await load_platform_settings(conn, for_update=True)
        entries = [e for e in current.media_endpoint_allowlist if e.host != entry.host] + [entry]
        return await _save(conn, current, "media_endpoint_allowlist", entries, updated_by)


async def allowlist_remove(engine: AsyncEngine, host: str, *, updated_by: str) -> PlatformSettings:
    async with engine.begin() as conn:
        current = await load_platform_settings(conn, for_update=True)
        entries = [e for e in current.media_endpoint_allowlist if e.host != host.lower()]
        return await _save(conn, current, "media_endpoint_allowlist", entries, updated_by)


def is_allowlisted(settings: PlatformSettings, host: str) -> bool:
    return any(entry.host == host.lower() for entry in settings.media_endpoint_allowlist)
