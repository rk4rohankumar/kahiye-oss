from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import structlog
from psycopg.errors import UniqueViolation
from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.audio.fallback import fallback_is_current
from kahiye.contracts.opsapi import CarrierAccountView, NumberPatch, NumberRegister, NumberView
from kahiye.core.anchoring import AnchoringRefused, IpRanges, Resolver, check_anchoring
from kahiye.core.audit import Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import Kms
from kahiye.core.models.config import Agent, AgentVersion
from kahiye.core.models.telephony import CarrierAccount, PhoneNumber
from kahiye.core.models.tenancy import Tenant
from kahiye.core.platform_settings import PlatformSettings, load_platform_settings
from kahiye.core.settings import Settings
from kahiye.core.storage import fallback_xml_key
from kahiye.core.urls import VoiceUrlError, voice_url
from kahiye.telephony.creds import CarrierCredsError, SecretCache
from kahiye.telephony.plivo.applications import PlivoApiError, link_number, upsert_application
from kahiye.tenants.settings import TenantSettings

__all__ = [
    "AgentNotInbound",
    "AnchoringRefused",
    "CarrierError",
    "FallbackNotPublished",
    "NumberDeps",
    "NumberTaken",
    "UnknownCarrierAccount",
    "UnknownNumber",
    "VoiceHostMissing",
    "list_carrier_accounts",
    "list_numbers",
    "register",
    "update_number",
]

VIEW_COLUMNS = (
    PhoneNumber.id,
    PhoneNumber.e164,
    PhoneNumber.alias,
    PhoneNumber.carrier_account_id,
    PhoneNumber.series,
    PhoneNumber.purposes,
    PhoneNumber.inbound_enabled,
    PhoneNumber.inbound_default_agent_id,
    PhoneNumber.inbound_reserve_slots,
    PhoneNumber.paused_at,
)
MAX_RESERVE = 20
LIVE_E164_KEY = "phone_numbers_live_e164_key"
logger = structlog.get_logger()
AUDITED = ("alias", "inbound_reserve_slots", "inbound_enabled", "inbound_default_agent_id", "paused_at")


class NumberTaken(Exception):
    pass


class UnknownCarrierAccount(Exception):
    pass


class UnknownNumber(Exception):
    pass


class FallbackNotPublished(Exception):
    pass


class AgentNotInbound(Exception):
    pass


class CarrierError(Exception):
    pass


class VoiceHostMissing(Exception):
    pass


@dataclass(frozen=True)
class NumberDeps:
    db: AsyncEngine
    http: httpx.AsyncClient
    kms: Kms
    settings: Settings
    resolve: Resolver
    ranges: IpRanges


def view(row: object) -> NumberView:
    return NumberView.model_validate(row, from_attributes=True)


async def list_numbers(db: AsyncEngine, tenant_id: UUID) -> list[NumberView]:
    async with tenant_tx(db, tenant_id) as conn:
        rows = await conn.execute(
            select(*VIEW_COLUMNS)
            .where(PhoneNumber.released_at.is_(None))
            .order_by(PhoneNumber.created_at, PhoneNumber.id)
        )
        return [view(row) for row in rows]


async def list_carrier_accounts(db: AsyncEngine, tenant_id: UUID) -> list[CarrierAccountView]:
    async with tenant_tx(db, tenant_id) as conn:
        rows = await conn.execute(
            select(CarrierAccount.id, CarrierAccount.provider, CarrierAccount.auth_id).order_by(
                CarrierAccount.created_at, CarrierAccount.id
            )
        )
        return [CarrierAccountView.model_validate(row, from_attributes=True) for row in rows]


async def check_inbound_agent(conn: AsyncConnection, agent_id: UUID | None) -> None:
    config = await conn.scalar(
        select(AgentVersion.config)
        .join(Agent, Agent.current_version_id == AgentVersion.id)
        .where(
            Agent.id == agent_id
            if agent_id is not None
            else Agent.id == select(Tenant.default_agent_id).scalar_subquery()
        )
    )
    if config is None:
        raise AgentNotInbound("the default agent has no published version")
    if "inbound" not in config.get("directions", []):
        raise AgentNotInbound("the default agent's published version does not allow inbound calls")


async def anchored(deps: NumberDeps, platform: PlatformSettings, now: datetime) -> None:
    try:
        host = urlsplit(voice_url(deps.settings, "/")).hostname or ""
    except VoiceUrlError as err:
        raise VoiceHostMissing("the voice host is not configured") from err
    await check_anchoring(host, platform, resolve=deps.resolve, ranges=deps.ranges, now=now)


async def register(
    deps: NumberDeps, tenant_id: UUID, body: NumberRegister, actor: Actor, now: datetime
) -> tuple[NumberView, bool]:
    """Register a number and push it to the carrier; returns the view and whether it is new.

    Re-registering a live number of this tenant on the same carrier account re-pushes it (the carrier calls are
    idempotent), which is how a failed push is retried.
    """
    async with deps.db.connect() as conn:
        owner = (
            await conn.execute(
                text(
                    "SELECT tenant_id, phone_number_id, carrier_account_id FROM platform.resolve_inbound_number(:e164)"
                ),
                {"e164": body.e164},
            )
        ).first()
    if owner is not None and (owner.tenant_id != tenant_id or owner.carrier_account_id != body.carrier_account_id):
        raise NumberTaken(body.e164)
    async with tenant_tx(deps.db, tenant_id) as conn:
        if not await conn.scalar(select(CarrierAccount.id).where(CarrierAccount.id == body.carrier_account_id)):
            raise UnknownCarrierAccount(str(body.carrier_account_id))
        platform = await load_platform_settings(conn)
        tenant_settings = TenantSettings.model_validate(await conn.scalar(select(Tenant.settings)))
        if owner is None and body.inbound_default_agent_id is not None:
            await check_inbound_agent(conn, body.inbound_default_agent_id)
    await anchored(deps, platform, now)
    if owner is not None:
        await link(deps, tenant_id, owner.phone_number_id, body.carrier_account_id, body.e164, actor)
        return await number_view(deps, tenant_id, owner.phone_number_id), False
    reserve = body.inbound_reserve_slots
    if reserve is None:
        reserve = min(tenant_settings.limits.inbound_reserve_slots, MAX_RESERVE)
    number_id = new_id()
    try:
        async with tenant_tx(deps.db, tenant_id) as conn:
            await conn.execute(
                insert(PhoneNumber).values(
                    id=number_id,
                    tenant_id=tenant_id,
                    e164=body.e164,
                    alias=body.alias,
                    carrier_account_id=body.carrier_account_id,
                    series=body.series,
                    purposes=list(body.purposes),
                    inbound_enabled=False,
                    inbound_default_agent_id=body.inbound_default_agent_id,
                    inbound_reserve_slots=reserve,
                )
            )
            await write_audit(
                conn,
                tenant_id,
                actor,
                "number.registered",
                "phone_number",
                str(number_id),
                after={
                    "e164": body.e164,
                    "carrier_account_id": str(body.carrier_account_id),
                    "inbound_reserve_slots": reserve,
                },
            )
    except IntegrityError as err:
        if isinstance(err.orig, UniqueViolation) and err.orig.diag.constraint_name == LIVE_E164_KEY:
            raise NumberTaken(body.e164) from err
        raise
    await link(deps, tenant_id, number_id, body.carrier_account_id, body.e164, actor)
    return await number_view(deps, tenant_id, number_id), True


async def number_view(deps: NumberDeps, tenant_id: UUID, number_id: UUID) -> NumberView:
    async with tenant_tx(deps.db, tenant_id) as conn:
        return view((await conn.execute(select(*VIEW_COLUMNS).where(PhoneNumber.id == number_id))).one())


async def link(
    deps: NumberDeps, tenant_id: UUID, number_id: UUID, carrier_account_id: UUID, e164: str, actor: Actor
) -> None:
    """Push the number to the carrier; a failure is audited as number.carrier_failed and logged with the detail."""
    try:
        await push_application(deps, tenant_id, carrier_account_id, e164)
    except CarrierError as err:
        logger.warning("carrier_push_failed", tenant_id=str(tenant_id), number_id=str(number_id), error=str(err))
        async with tenant_tx(deps.db, tenant_id) as conn:
            await write_audit(conn, tenant_id, actor, "number.carrier_failed", "phone_number", str(number_id))
        raise


async def push_application(deps: NumberDeps, tenant_id: UUID, carrier_account_id: UUID, e164: str) -> None:
    async with tenant_tx(deps.db, tenant_id) as conn:
        app_id = await conn.scalar(select(CarrierAccount.plivo_app_id).where(CarrierAccount.id == carrier_account_id))
        try:
            creds = await SecretCache(deps.kms).carrier_creds(conn, carrier_account_id)
        except CarrierCredsError as err:
            raise CarrierError(str(err)) from err
    fallback_base = deps.settings.fallback_base_url
    try:
        app_id = await upsert_application(
            deps.http,
            api_base=creds.api_base,
            auth_id=creds.auth_id,
            auth_token=creds.auth_token,
            app_id=app_id,
            app_name=f"kahiye-{deps.settings.env}-{tenant_id.hex[-8:]}",
            answer_url=voice_url(deps.settings, "/plivo/answer"),
            hangup_url=voice_url(deps.settings, "/plivo/hangup"),
            fallback_answer_url=""
            if fallback_base is None
            else f"{fallback_base.rstrip('/')}/{fallback_xml_key(tenant_id)}",
        )
        async with tenant_tx(deps.db, tenant_id) as conn:
            await conn.execute(
                update(CarrierAccount).where(CarrierAccount.id == carrier_account_id).values(plivo_app_id=app_id)
            )
        await link_number(
            deps.http,
            api_base=creds.api_base,
            auth_id=creds.auth_id,
            auth_token=creds.auth_token,
            e164=e164,
            app_id=app_id,
        )
    except (PlivoApiError, httpx.HTTPError) as err:
        raise CarrierError(f"the carrier refused the number: {err}") from err


async def update_number(
    deps: NumberDeps, tenant_id: UUID, number_id: UUID, patch: NumberPatch, actor: Actor, now: datetime
) -> NumberView:
    sent = patch.model_fields_set
    async with tenant_tx(deps.db, tenant_id) as conn:
        row = (
            await conn.execute(
                select(*VIEW_COLUMNS)
                .where(PhoneNumber.id == number_id, PhoneNumber.released_at.is_(None))
                .with_for_update()
            )
        ).one_or_none()
        if row is None:
            raise UnknownNumber(str(number_id))
        wanted: dict[str, object] = {k: getattr(patch, k) for k in ("alias", "inbound_default_agent_id") if k in sent}
        wanted |= {k: v for k in ("inbound_reserve_slots", "inbound_enabled") if (v := getattr(patch, k)) is not None}
        if patch.paused is not None:
            wanted["paused_at"] = now if patch.paused else None
        changes = {k: v for k, v in wanted.items() if v != getattr(row, k)}
        if patch.paused is not None and (patch.paused == (row.paused_at is not None)):
            changes.pop("paused_at", None)
        agent_id = changes.get("inbound_default_agent_id", row.inbound_default_agent_id)
        assert agent_id is None or isinstance(agent_id, UUID)
        inbound = changes.get("inbound_enabled", row.inbound_enabled)
        if changes.get("inbound_enabled") is True:
            if not await fallback_is_current(conn, deps.settings, tenant_id):
                raise FallbackNotPublished("the fallback XML is not published for the tenant's current settings")
            await check_inbound_agent(conn, agent_id)
        elif "inbound_default_agent_id" in changes and (inbound or agent_id is not None):
            await check_inbound_agent(conn, agent_id)
        if changes:
            await conn.execute(update(PhoneNumber).where(PhoneNumber.id == number_id).values(changes))
            await write_audit(
                conn,
                tenant_id,
                actor,
                "number.updated",
                "phone_number",
                str(number_id),
                before={k: _json(getattr(row, k)) for k in changes},
                after={k: _json(v) for k, v in changes.items()},
            )
        return view((await conn.execute(select(*VIEW_COLUMNS).where(PhoneNumber.id == number_id))).one())


def _json(value: object) -> object:
    return value.isoformat() if isinstance(value, datetime) else str(value) if isinstance(value, UUID) else value
