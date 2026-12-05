from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import Insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.audio import Speech, SpeechError
from kahiye.audio.fallback import FallbackRefused, fallback_is_current, publish_fallback_xml
from kahiye.contracts import E164, AgentConfig, HoursWindow, PersonaConfig
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import Kms, secret_context
from kahiye.core.models import Base
from kahiye.core.models.config import Agent, AgentVersion, Persona, PersonaVersion
from kahiye.core.models.integrations import Integration
from kahiye.core.models.telephony import A2pDeclaration, CallingPolicy, CarrierAccount, PhoneNumber
from kahiye.core.models.tenancy import Secret, Tenant
from kahiye.core.platform_settings import is_allowlisted, load_platform_settings
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage, StorageError
from kahiye.core.urls import voice_url
from kahiye.telephony.plivo.applications import PLIVO_API_BASE, link_number, upsert_application
from kahiye.tenants.api_keys import SCOPES, NewApiKey, create_api_key, has_active_key
from kahiye.tenants.integrations import create_webhook_integration, rotate_webhook_secret, set_webhook_url
from kahiye.tenants.service import create_tenant, find_tenant_id
from kahiye.tenants.settings import TenantSettings

DEMO_SLUG = "demo"
WEBHOOK_EVENT = "call.escalated"
CARRIER_SECRET_NAME = "plivo-auth-token"
DEV_NUMBER_ALIAS = "kahiye-dev-1"
SERVICE_WINDOW = HoursWindow(days=["mon", "tue", "wed", "thu", "fri", "sat", "sun"], start="09:00", end="21:00")
STALE_CONFIG = (
    "the demo agent or persona no longer validates as AgentConfig/PersonaConfig v1;"
    " reset the dev database: docker compose -f compose.dev.yml down -v && make db"
)


class SeedRefused(Exception):
    pass


class SeedUsageError(Exception):
    pass


@dataclass(frozen=True)
class SeedResult:
    tenant_id: UUID
    created: bool
    plivo_app_id: str
    api_key: NewApiKey | None
    warnings: list[str]
    webhook_secret: str | None = None


def _e164(value: str, flag: str) -> str:
    try:
        return TypeAdapter(E164).validate_python(value)
    except ValidationError as err:
        raise SeedUsageError(f"{flag} must be an E.164 number such as +919000000001, got {value!r}") from err


def _upsert(model: type[Base], conflict: list[str], values: dict[str, Any]) -> Insert:
    stmt = pg_insert(model).values(values)
    changed = {key: stmt.excluded[key] for key in values if key not in {"id", *conflict}}
    return stmt.on_conflict_do_update(index_elements=conflict, set_=changed | {"updated_at": func.now()})


async def _check_demo_configs(conn: AsyncConnection) -> AgentConfig:
    agent = await conn.scalar(
        select(AgentVersion.config)
        .join(Agent, Agent.current_version_id == AgentVersion.id)
        .join(Tenant, Tenant.default_agent_id == Agent.id)
    )
    try:
        config = AgentConfig.model_validate(agent)
        persona = await conn.scalar(
            select(PersonaVersion.config)
            .join(Persona, Persona.current_version_id == PersonaVersion.id)
            .where(Persona.id == config.default_persona_id)
        )
        PersonaConfig.model_validate(persona)
    except ValidationError as err:
        raise SeedRefused(STALE_CONFIG) from err
    return config


async def seed_dev(
    settings: Settings,
    engine: AsyncEngine,
    kms: Kms,
    http: httpx.AsyncClient,
    *,
    number: str,
    fallback_e164: str | None,
    a2p_dlt_ref: str | None,
    new_key: bool,
    storage: Storage | None = None,
    speech: Speech | None = None,
    webhook_url: str | None = None,
    new_webhook_secret: bool = False,
) -> SeedResult:
    if settings.env != "dev":
        raise SeedRefused(f"seed-dev runs only when KAHIYE_ENV=dev, not {settings.env}")
    auth_id, auth_token = settings.plivo_auth_id, settings.plivo_auth_token
    if auth_id is None or auth_token is None:
        raise SeedRefused("seed-dev needs KAHIYE_PLIVO_AUTH_ID and KAHIYE_PLIVO_AUTH_TOKEN")
    number = _e164(number, "--number")
    if fallback_e164 is not None:
        fallback_e164 = _e164(fallback_e164, "--fallback-e164")
    if webhook_url is not None and not webhook_url.startswith("https://"):
        raise SeedUsageError(f"--webhook-url must be an https:// URL, got {webhook_url!r}")
    host = urlsplit(voice_url(settings, "/")).hostname or ""
    tenant_id = await find_tenant_id(engine, DEMO_SLUG)
    async with engine.connect() as conn:
        platform = await load_platform_settings(conn)
        owner = (
            await conn.execute(
                text("SELECT tenant_id, phone_number_id FROM platform.resolve_inbound_number(:e164)"), {"e164": number}
            )
        ).first()
    if not is_allowlisted(platform, host):
        raise SeedRefused(
            f"{host} is not in the media-endpoint allowlist;"
            f" run: kahiye platform-settings allowlist add {host} --adr <n>"
        )
    if owner is not None and owner.tenant_id != tenant_id:
        raise SeedRefused(f"{number} is registered to another tenant")
    created = tenant_id is None
    if tenant_id is None:
        if fallback_e164 is None:
            raise SeedUsageError("--fallback-e164 is required when the demo tenant does not exist")
        ids = await create_tenant(
            engine,
            slug=DEMO_SLUG,
            legal_name="Demo",
            sector="other",
            timezone="Asia/Kolkata",
            default_locale="hi-IN",
            internal=True,
            tenant_settings=TenantSettings(fallback_e164=fallback_e164),
        )
        tenant_id = ids.tenant_id

    warnings: list[str] = []
    async with tenant_tx(engine, tenant_id) as conn:
        demo_agent = await _check_demo_configs(conn)
        tenant_settings = TenantSettings.model_validate(await conn.scalar(select(Tenant.settings)))
        changes: dict[str, Any] = {}
        if fallback_e164 is not None and tenant_settings.fallback_e164 != fallback_e164:
            changes["fallback_e164"] = fallback_e164
        if tenant_settings.fallback_locale is None:
            changes["fallback_locale"] = demo_agent.languages.default
        if changes:
            tenant_settings = TenantSettings.model_validate(tenant_settings.model_dump() | changes)
            await conn.execute(update(Tenant).values(settings=tenant_settings.model_dump(mode="json")))
        number_id = owner.phone_number_id if owner else new_id()
        enabled = await conn.scalar(select(PhoneNumber.inbound_enabled).where(PhoneNumber.id == number_id))
        secret_id = await conn.scalar(select(Secret.id).where(Secret.name == CARRIER_SECRET_NAME)) or new_id()
        ciphertext, kms_key_id = kms.encrypt(
            auth_token.get_secret_value().encode(), secret_context(tenant_id, secret_id)
        )
        await conn.execute(
            _upsert(
                Secret,
                ["tenant_id", "name"],
                {
                    "id": secret_id,
                    "tenant_id": tenant_id,
                    "name": CARRIER_SECRET_NAME,
                    "purpose": "carrier",
                    "ciphertext": ciphertext,
                    "kms_key_id": kms_key_id,
                },
            )
        )
        carrier = (
            await conn.execute(
                _upsert(
                    CarrierAccount,
                    ["tenant_id", "provider", "auth_id"],
                    {
                        "id": new_id(),
                        "tenant_id": tenant_id,
                        "provider": "plivo",
                        "auth_id": auth_id,
                        "token_secret_id": secret_id,
                        "api_base": PLIVO_API_BASE,
                        "pacing_key": auth_id,
                    },
                ).returning(CarrierAccount.id, CarrierAccount.plivo_app_id)
            )
        ).one()
        policy_id = await conn.scalar(
            select(CallingPolicy.id).where(CallingPolicy.purpose == "service").order_by(CallingPolicy.created_at)
        )
        await conn.execute(
            _upsert(
                CallingPolicy,
                ["id"],
                {
                    "id": policy_id or new_id(),
                    "tenant_id": tenant_id,
                    "purpose": "service",
                    "windows": [SERVICE_WINDOW.model_dump(mode="json")],
                    "caps": {},
                },
            )
        )
        a2p_id = await conn.scalar(select(A2pDeclaration.id).where(A2pDeclaration.cli_ranges.contains([number])))
        recorded = {"status": "recorded", "dlt_ref": a2p_dlt_ref, "declared_at": func.now()} if a2p_dlt_ref else {}
        a2p_id, a2p_status = (
            await conn.execute(
                _upsert(
                    A2pDeclaration,
                    ["id"],
                    {
                        "id": a2p_id or new_id(),
                        "tenant_id": tenant_id,
                        "cli_ranges": [number],
                        "purposes": ["service"],
                    }
                    | recorded,
                ).returning(A2pDeclaration.id, A2pDeclaration.status)
            )
        ).one()
        if a2p_status != "recorded":
            warnings.append(
                f"the a2p declaration for {number} is {a2p_status}: outbound calls from it are blocked from"
                f" a2p_enforce_from ({platform.a2p_enforce_from}); record it with --a2p-dlt-ref"
            )
        await conn.execute(
            _upsert(
                PhoneNumber,
                ["id"],
                {
                    "id": number_id,
                    "tenant_id": tenant_id,
                    "e164": number,
                    "alias": DEV_NUMBER_ALIAS,
                    "carrier_account_id": carrier.id,
                    "series": "landline_10d",
                    "purposes": ["service"],
                    "a2p_declaration_id": a2p_id,
                    "inbound_enabled": bool(enabled),
                    "inbound_reserve_slots": tenant_settings.limits.inbound_reserve_slots,
                },
            )
        )

    token = auth_token.get_secret_value()
    app_id = await upsert_application(
        http,
        api_base=PLIVO_API_BASE,
        auth_id=auth_id,
        auth_token=token,
        app_id=carrier.plivo_app_id,
        app_name=f"kahiye-{settings.env}-demo",
        answer_url=voice_url(settings, "/plivo/answer"),
        hangup_url=voice_url(settings, "/plivo/hangup"),
        fallback_answer_url="",
    )
    async with tenant_tx(engine, tenant_id) as conn:
        await conn.execute(update(CarrierAccount).where(CarrierAccount.id == carrier.id).values(plivo_app_id=app_id))
    await link_number(http, api_base=PLIVO_API_BASE, auth_id=auth_id, auth_token=token, e164=number, app_id=app_id)

    warnings += await _enable_inbound(settings, engine, storage, speech, tenant_id, number_id, number)
    api_key = None
    if new_key or not await has_active_key(engine, tenant_id):
        api_key = await create_api_key(engine, tenant_id, name="seed-dev", scopes=SCOPES, env=settings.env)
    webhook_secret = await _webhook(engine, kms, tenant_id, webhook_url, new_webhook_secret)
    return SeedResult(
        tenant_id=tenant_id,
        created=created,
        plivo_app_id=app_id,
        api_key=api_key,
        warnings=warnings,
        webhook_secret=webhook_secret,
    )


async def _enable_inbound(
    settings: Settings,
    engine: AsyncEngine,
    storage: Storage | None,
    speech: Speech | None,
    tenant_id: UUID,
    number_id: UUID,
    number: str,
) -> list[str]:
    warnings = []
    async with tenant_tx(engine, tenant_id) as conn:
        current = await fallback_is_current(conn, settings, tenant_id)
    if not current:
        if storage is None or speech is None:
            warnings.append("fallback XML not published: set the storage settings and KAHIYE_SARVAM_API_KEY")
        else:
            try:
                await publish_fallback_xml(engine, storage, speech, settings, tenant_id)
            except (FallbackRefused, SpeechError, StorageError) as err:
                warnings.append(f"fallback XML not published: {err}")
        async with tenant_tx(engine, tenant_id) as conn:
            current = await fallback_is_current(conn, settings, tenant_id)
    async with tenant_tx(engine, tenant_id) as conn:
        await conn.execute(update(PhoneNumber).where(PhoneNumber.id == number_id).values(inbound_enabled=current))
    if not current:
        warnings.append(f"inbound calls to {number} stay disabled until the fallback XML is published")
    return warnings


async def _webhook(engine: AsyncEngine, kms: Kms, tenant_id: UUID, url: str | None, rotate: bool) -> str | None:
    async with tenant_tx(engine, tenant_id) as conn:
        integration_id = await conn.scalar(
            select(Integration.id).where(Integration.kind == "webhook").order_by(Integration.created_at).limit(1)
        )
    secret = None
    if url is not None:
        if integration_id is None:
            integration_id, secret = await create_webhook_integration(
                engine, kms, tenant_id, url=url, events=[WEBHOOK_EVENT]
            )
        else:
            await set_webhook_url(engine, tenant_id, integration_id, url=url)
    if rotate:
        if integration_id is None:
            raise SeedUsageError("--new-webhook-secret needs a webhook integration: pass --webhook-url first")
        secret = await rotate_webhook_secret(engine, kms, tenant_id, integration_id)
    return secret
