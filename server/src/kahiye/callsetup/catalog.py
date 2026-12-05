"""Loads what `route()` and `check_rules()` read about a tenant, in one place, inside the caller's transaction."""

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from kahiye.callee.contacts import by_key, load_defs
from kahiye.contracts.routing import RoutingRule
from kahiye.core.models.config import Agent, AgentVersion, Persona, PersonaVersion, RoutingRuleRow
from kahiye.core.models.tenancy import Tenant
from kahiye.routing import AgentFacts, PersonaFacts, RoutingCatalog


def _uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value))
    except ValueError:
        return None


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _agent_facts(agent_id: UUID, slug: str, version_id: UUID | None, config: Any) -> AgentFacts | None:
    """Facts from the published config, or from the draft when unpublished; a draft without a usable
    default persona is left out, which every reader treats as unpublished."""
    config = config if isinstance(config, dict) else {}
    persona_id = _uuid(config.get("default_persona_id"))
    if persona_id is None:
        return None
    languages = config.get("languages") if isinstance(config.get("languages"), dict) else {}
    allowed = tuple(str(locale) for locale in _list(languages.get("allowed")))
    default = str(languages.get("default") or (allowed[0] if allowed else ""))
    directions = frozenset(str(d) for d in _list(config.get("directions")))
    return AgentFacts(agent_id, slug, version_id, directions, persona_id, allowed, default)


def _persona_facts(persona_id: UUID, slug: str, version_id: UUID | None, config: Any) -> PersonaFacts:
    languages = _list(config.get("languages")) if isinstance(config, dict) else []
    return PersonaFacts(persona_id, slug, version_id, frozenset(str(locale) for locale in languages))


async def _agents(conn: AsyncConnection) -> dict[UUID, AgentFacts]:
    query = (
        select(Agent.id, Agent.slug, Agent.current_version_id, Agent.draft_config, AgentVersion.config)
        .outerjoin(AgentVersion, AgentVersion.id == Agent.current_version_id)
        .where(Agent.archived_at.is_(None))
    )
    found: dict[UUID, AgentFacts] = {}
    for row in await conn.execute(query):
        version = row.current_version_id
        facts = _agent_facts(row.id, row.slug, version, row.config if version is not None else row.draft_config)
        if facts is not None:
            found[row.id] = facts
    return found


async def _personas(conn: AsyncConnection) -> dict[UUID, PersonaFacts]:
    query = (
        select(Persona.id, Persona.slug, Persona.current_version_id, Persona.draft_config, PersonaVersion.config)
        .outerjoin(PersonaVersion, PersonaVersion.id == Persona.current_version_id)
        .where(Persona.archived_at.is_(None))
    )
    return {
        row.id: _persona_facts(
            row.id, row.slug, row.current_version_id, row.config if row.current_version_id else row.draft_config
        )
        for row in await conn.execute(query)
    }


async def load_rules(conn: AsyncConnection) -> tuple[RoutingRule, ...]:
    columns = (
        RoutingRuleRow.id,
        RoutingRuleRow.name,
        RoutingRuleRow.enabled,
        RoutingRuleRow.conditions,
        RoutingRuleRow.agent_id,
        RoutingRuleRow.persona_id,
        RoutingRuleRow.variables,
    )
    rows = await conn.execute(select(*columns).order_by(RoutingRuleRow.position))
    return tuple(RoutingRule.model_validate(dict(row._mapping)) for row in rows)


async def load_routing_catalog(conn: AsyncConnection, tenant_id: UUID) -> RoutingCatalog:
    tenant = (
        await conn.execute(
            select(Tenant.ruleset_version, Tenant.default_agent_id, Tenant.timezone).where(Tenant.id == tenant_id)
        )
    ).one()
    return RoutingCatalog(
        ruleset_version=tenant.ruleset_version,
        rules=await load_rules(conn),
        agents=await _agents(conn),
        personas=await _personas(conn),
        tenant_default_agent_id=tenant.default_agent_id,
        attrs=by_key(await load_defs(conn)),
        tenant_timezone=tenant.timezone,
    )
