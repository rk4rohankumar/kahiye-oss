from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields
from typing import Literal
from uuid import UUID

from psycopg.errors import UniqueViolation
from sqlalchemy import insert, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.contracts import Locale, TurnProfileRef
from kahiye.contracts.authapi import RESERVED_TENANT_SLUGS
from kahiye.core.audit import SYSTEM, Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import Agent, Persona
from kahiye.core.models.platform import PlatformSettingsRow
from kahiye.core.models.tenancy import Tenant
from kahiye.tenants.configs import insert_published
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import STARTER_SLUG, starter_agent, starter_persona

Sector = Literal["bfsi", "utilities", "logistics", "govt", "other"]


@dataclass(frozen=True)
class TenantIds:
    tenant_id: UUID
    persona_id: UUID
    persona_version_id: UUID
    agent_id: UUID
    agent_version_id: UUID


class TenantExists(Exception):
    pass


class ReservedSlug(ValueError):
    pass


async def create_tenant(
    engine: AsyncEngine,
    *,
    slug: str,
    legal_name: str,
    sector: Sector,
    timezone: str,
    default_locale: Locale,
    internal: bool,
    tenant_settings: TenantSettings,
    actor: Actor = SYSTEM,
    then: Callable[[AsyncConnection, TenantIds], Awaitable[None]] | None = None,
) -> TenantIds:
    """Create the tenant with its starter persona and agent; `then` runs inside the same transaction."""
    if slug in RESERVED_TENANT_SLUGS:
        raise ReservedSlug(f"the slug {slug} is reserved")
    ids = TenantIds(*(new_id() for _ in fields(TenantIds)))
    if internal and "personal_data_enabled" not in tenant_settings.model_fields_set:
        tenant_settings = tenant_settings.model_copy(update={"personal_data_enabled": True})
    persona = starter_persona(default_locale)
    try:
        async with tenant_tx(engine, ids.tenant_id) as conn:
            profile = await conn.scalar(select(PlatformSettingsRow.default_turn_profile))
            agent = starter_agent(
                persona_id=ids.persona_id, locale=default_locale, turn_profile=TurnProfileRef.model_validate(profile)
            )
            await conn.execute(
                insert(Tenant).values(
                    id=ids.tenant_id,
                    slug=slug,
                    legal_name=legal_name,
                    sector=sector,
                    status="active",
                    timezone=timezone,
                    default_locale=default_locale,
                    default_agent_id=ids.agent_id,
                    india_only_processing=True,
                    telemarketer_mode="tenant_is_tm",
                    internal=internal,
                    ruleset_version=0,
                    settings=tenant_settings.model_dump(mode="json"),
                )
            )
            await conn.execute(
                insert(Persona).values(
                    id=ids.persona_id,
                    tenant_id=ids.tenant_id,
                    slug=STARTER_SLUG,
                    name="Starter persona",
                    draft_config=persona.model_dump(mode="json"),
                    revision=1,
                )
            )
            await insert_published(
                conn, "persona", ids.tenant_id, ids.persona_id, persona, version_id=ids.persona_version_id
            )
            await conn.execute(
                insert(Agent).values(
                    id=ids.agent_id,
                    tenant_id=ids.tenant_id,
                    slug=STARTER_SLUG,
                    name="Starter agent",
                    draft_config=agent.model_dump(mode="json"),
                    revision=1,
                )
            )
            await insert_published(conn, "agent", ids.tenant_id, ids.agent_id, agent, version_id=ids.agent_version_id)
            await write_audit(
                conn,
                ids.tenant_id,
                actor,
                "tenant.created",
                "tenant",
                str(ids.tenant_id),
                after={"slug": slug, "sector": sector, "internal": internal},
            )
            if then is not None:
                await then(conn, ids)
    except IntegrityError as err:
        if isinstance(err.orig, UniqueViolation) and err.orig.diag.constraint_name == "tenants_slug_key":
            raise TenantExists(slug) from err
        raise
    return ids


async def find_tenant_id(engine: AsyncEngine, slug: str) -> UUID | None:
    async with engine.connect() as conn:
        tenant_ids = (await conn.execute(text("SELECT * FROM platform.list_tenants()"))).scalars().all()
    for tenant_id in tenant_ids:
        async with tenant_tx(engine, tenant_id) as conn:
            if await conn.scalar(select(Tenant.id).where(Tenant.slug == slug)):
                return tenant_id
    return None
