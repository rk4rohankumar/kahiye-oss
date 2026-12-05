"""Shared set-up for the routing-rules service and API tests: a tenant with published agents and personas."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import procrastinate
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.compiler import load_platform_texts
from kahiye.contracts import TurnProfileRef
from kahiye.core.audit import SYSTEM
from kahiye.jobs import app as jobs_app
from kahiye.tenants import configs
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import starter_agent, starter_persona

PLATFORM = load_platform_texts()
PSTN_C = TurnProfileRef(name="pstn_c", version=1)


@dataclass
class JobsSpy:
    """The real job app plus a record of every `defer_prerender` the rules service makes."""

    app: procrastinate.App
    prerenders: list[tuple[UUID, UUID | None]] = field(default_factory=list)


async def open_jobs(dsn: str) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


async def new_tenant(rw_engine: AsyncEngine, slug: str = "acme") -> TenantIds:
    return await create_tenant(
        rw_engine,
        slug=slug,
        legal_name="Acme Pvt Ltd",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(brand={"hi-IN": "Acme"}),
    )


def persona_json(name: str) -> dict[str, Any]:
    return starter_persona("hi-IN").model_copy(update={"display_name": name}).model_dump(mode="json")


def agent_json(persona_id: UUID, *, directions: tuple[str, ...] = ("inbound", "outbound")) -> dict[str, Any]:
    agent = starter_agent(persona_id=persona_id, locale="hi-IN", turn_profile=PSTN_C).model_dump(mode="json")
    return agent | {"directions": list(directions)}


async def publish(
    rw_engine: AsyncEngine, jobs: procrastinate.App, tenant_id: UUID, kind: configs.Kind, slug: str, config: dict
) -> UUID:
    row = await configs.create(rw_engine, tenant_id, kind, slug=slug, name=slug.title(), config=config, actor=SYSTEM)
    await configs.publish(rw_engine, jobs, tenant_id, kind, row.id, if_match=1, platform=PLATFORM, actor=SYSTEM)
    return row.id


async def draft(rw_engine: AsyncEngine, tenant_id: UUID, kind: configs.Kind, slug: str, config: dict) -> UUID:
    row = await configs.create(rw_engine, tenant_id, kind, slug=slug, name=slug.title(), config=config, actor=SYSTEM)
    return row.id
