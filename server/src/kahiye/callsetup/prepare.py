import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import structlog
from pydantic import BaseModel, ValidationError
from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.callee.lookup import LookupClient, LookupTarget
from kahiye.callee.resolve import ResolvedCallee, lookup_budget, resolve_callee
from kahiye.callsetup.catalog import load_routing_catalog
from kahiye.compiler import CompileInputs, compile_plan, load_platform_texts
from kahiye.contracts import (
    AgentConfig,
    CalleeContext,
    CallRequest,
    CallSetupInputs,
    ComplianceSnapshot,
    Faults,
    PersonaConfig,
    PreparedCall,
    TurnProfile,
    config_hash,
)
from kahiye.contracts.callsetup import LookupTrace
from kahiye.contracts.contacts import ContactAttributeDef
from kahiye.core.db import tenant_tx
from kahiye.core.models.config import Agent, AgentVersion, AudioCacheEntry, Persona, PersonaVersion
from kahiye.core.models.platform import TurnProfileRow
from kahiye.core.models.telephony import PhoneNumber
from kahiye.core.models.tenancy import Tenant
from kahiye.core.platform_settings import PlatformSettings, load_platform_settings
from kahiye.core.settings import Env
from kahiye.routing import RequestRefused, RouteInputs, RouteResult, RoutingCatalog, RoutingImpossible, route
from kahiye.tenants.integrations import load_lookup_target
from kahiye.tenants.settings import TenantSettings

WRITE_BY_S = 1.6
DIAL_WRITE_BY_S = 10.0
logger = structlog.get_logger()


class PrepareRefused(Exception):
    pass


def faults_allowed(env: Env, internal: bool) -> bool:
    return env in ("dev", "test") or internal


def _number_source[M: BaseModel](model: type[M], data: Any, warning: str, warnings: list[str]) -> M | None:
    if data is None:
        return None
    try:
        return model.model_validate(data)
    except ValidationError:
        warnings.append(warning)
        return None


@dataclass(frozen=True)
class DefaultAgent:
    legal_name: str
    internal: bool
    timezone: str
    settings: TenantSettings
    agent_name: str
    agent_version_id: UUID | None
    agent: AgentConfig
    persona_version_id: UUID
    persona: PersonaConfig


def _validated[M: BaseModel](model: type[M], data: Any, what: str) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as err:
        raise PrepareRefused(f"the stored {what} no longer validates as {model.__name__}: republish it") from err


@dataclass(frozen=True)
class PublishedAgent:
    agent_id: UUID
    name: str
    version_id: UUID
    config: AgentConfig


@dataclass(frozen=True)
class PublishedPersona:
    version_id: UUID
    config: PersonaConfig


async def find_published_agent(conn: AsyncConnection, slug: str) -> PublishedAgent | None:
    row = (
        await conn.execute(
            select(Agent.id, Agent.name, AgentVersion.id.label("version_id"), AgentVersion.config)
            .join(AgentVersion, AgentVersion.id == Agent.current_version_id)
            .where(Agent.slug == slug, Agent.archived_at.is_(None))
        )
    ).one_or_none()
    if row is None:
        return None
    return PublishedAgent(row.id, row.name, row.version_id, _validated(AgentConfig, row.config, f"agent {slug}"))


async def _published_persona(conn: AsyncConnection, *where: ColumnElement[bool]) -> PublishedPersona | None:
    row = (
        await conn.execute(
            select(PersonaVersion.id, PersonaVersion.config)
            .join(Persona, Persona.current_version_id == PersonaVersion.id)
            .where(*where)
        )
    ).one_or_none()
    return None if row is None else PublishedPersona(row.id, _validated(PersonaConfig, row.config, "persona"))


async def find_published_persona(conn: AsyncConnection, slug: str) -> PublishedPersona | None:
    return await _published_persona(conn, Persona.slug == slug, Persona.archived_at.is_(None))


async def load_default_agent(conn: AsyncConnection, tenant_id: UUID) -> DefaultAgent:
    tenant = (
        await conn.execute(
            select(
                Tenant.legal_name,
                Tenant.internal,
                Tenant.timezone,
                Tenant.settings,
                Agent.name.label("agent_name"),
                AgentVersion.id.label("agent_version_id"),
                AgentVersion.config.label("agent_config"),
            )
            .join(Agent, Agent.id == Tenant.default_agent_id)
            .join(AgentVersion, AgentVersion.id == Agent.current_version_id)
            .where(Tenant.id == tenant_id)
        )
    ).one_or_none()
    if tenant is None:
        raise PrepareRefused(f"tenant {tenant_id} has no published default agent")
    agent = _validated(AgentConfig, tenant.agent_config, "default agent")
    if (persona := await _published_persona(conn, Persona.id == agent.default_persona_id)) is None:
        raise PrepareRefused(f"persona {agent.default_persona_id} has no published version")
    return DefaultAgent(
        legal_name=tenant.legal_name,
        internal=tenant.internal,
        timezone=tenant.timezone,
        settings=_validated(TenantSettings, tenant.settings, "tenant settings"),
        agent_name=tenant.agent_name,
        agent_version_id=tenant.agent_version_id,
        agent=agent,
        persona_version_id=persona.version_id,
        persona=persona.config,
    )


async def load_ready_audio(conn: AsyncConnection, persona_version_id: UUID) -> dict[str, str]:
    entries = await conn.execute(
        select(AudioCacheEntry.cache_key, AudioCacheEntry.object_key).where(
            AudioCacheEntry.persona_version_id == persona_version_id,
            AudioCacheEntry.format == "ulaw8k",
            AudioCacheEntry.status == "ready",
        )
    )
    return dict(entries.all())


@dataclass(frozen=True)
class _Number:
    test_faults: Any
    test_turn_profile: Any
    inbound_default_agent_id: UUID | None


@dataclass(frozen=True)
class _Setup:
    platform: PlatformSettings
    legal_name: str
    internal: bool
    timezone: str
    settings: TenantSettings
    catalog: RoutingCatalog
    number: _Number | None
    target: LookupTarget | None


async def _load_setup(conn: AsyncConnection, inputs: CallSetupInputs) -> _Setup:
    tenant = (
        await conn.execute(
            select(Tenant.legal_name, Tenant.internal, Tenant.timezone, Tenant.settings).where(
                Tenant.id == inputs.tenant_id
            )
        )
    ).one()
    settings = _validated(TenantSettings, tenant.settings, "tenant settings")
    number = None
    if inputs.direction == "inbound":
        row = (
            await conn.execute(
                select(
                    PhoneNumber.test_faults, PhoneNumber.test_turn_profile, PhoneNumber.inbound_default_agent_id
                ).where(PhoneNumber.id == inputs.phone_number_id)
            )
        ).one_or_none()
        number = None if row is None else _Number(*row)
    looks_up = settings.personal_data_enabled and inputs.direction != "web" and inputs.callee_fixture is None
    return _Setup(
        platform=await load_platform_settings(conn),
        legal_name=tenant.legal_name,
        internal=tenant.internal,
        timezone=tenant.timezone,
        settings=settings,
        catalog=await load_routing_catalog(conn, inputs.tenant_id),
        number=number,
        target=await load_lookup_target(conn) if looks_up else None,
    )


def _test_overrides(
    inputs: CallSetupInputs, number: _Number | None, allowed: bool, warnings: list[str]
) -> tuple[Faults | None, TurnProfile | None, list[str]]:
    faults: Faults | None = None
    override: TurnProfile | None = None
    if number is not None:
        faults = _number_source(Faults, number.test_faults, "test_faults_invalid", warnings)
        override = _number_source(TurnProfile, number.test_turn_profile, "test_turn_profile_invalid", warnings)
    elif inputs.direction in ("outbound", "web") and inputs.request is not None:
        faults, override = inputs.request.faults, inputs.request.turn_profile_override
    dropped = []
    if faults is not None and (not allowed or (inputs.direction == "web" and not inputs.is_test)):
        faults = None
        dropped.append("faults_refused")
    if override is not None and not allowed:
        override = None
        dropped.append("turn_profile_refused")
    if dropped:
        logger.error("call_override_dropped", call_id=str(inputs.call_id), direction=inputs.direction, warnings=dropped)
    return faults, override, dropped


def _explicit(
    catalog: RoutingCatalog, request: CallRequest | None, draft: bool, direction: str
) -> tuple[UUID | None, UUID | None]:
    """Rank 1's ids from the request's slugs. Every refusal of an explicit request happens here, before the tenant
    lookup or any contact write; drafts are checked again once their own config is loaded."""
    if request is None:
        return None, None
    agent_id = persona_id = None
    if request.agent is not None:
        agent = next((a for a in catalog.agents.values() if a.slug == request.agent), None)
        if agent is None:
            raise PrepareRefused(f"agent {request.agent} {'does not exist' if draft else 'is not published'}")
        if not draft and agent.version_id is None:
            raise PrepareRefused(f"agent {request.agent} is not published")
        if not draft and direction != "web" and direction not in agent.directions:
            raise PrepareRefused(f"agent {request.agent} does not take {direction} calls")
        agent_id = agent.agent_id
    if request.persona is not None:
        persona = next((p for p in catalog.personas.values() if p.slug == request.persona), None)
        if persona is None or (not draft and persona.version_id is None):
            raise PrepareRefused(f"persona {request.persona} is not published")
        persona_id = persona.persona_id
    return agent_id, persona_id


def _route(
    route_inputs: RouteInputs, catalog: RoutingCatalog, request: CallRequest | None, tenant_id: UUID
) -> RouteResult:
    """route()'s two raises both refuse the call (Ruling 30); the answer webhook turns that into 503."""
    try:
        return route(route_inputs, catalog)
    except RoutingImpossible as err:
        default = catalog.agents.get(catalog.tenant_default_agent_id)
        if default is None or default.version_id is None:
            raise PrepareRefused(f"tenant {tenant_id} has no published default agent") from err
        raise PrepareRefused(f"the tenant default agent does not take {route_inputs.direction} calls") from err
    except RequestRefused as err:
        agent, persona = (request.agent, request.persona) if request is not None else (None, None)
        if err.code == "request_persona_not_published":
            raise PrepareRefused(f"persona {persona} is not published") from err
        raise PrepareRefused(f"agent {agent} is not published") from err


async def _load_agent(
    conn: AsyncConnection, agent_id: UUID, draft_revision: int | None
) -> tuple[str, UUID | None, AgentConfig]:
    if draft_revision is None:
        row = (
            await conn.execute(
                select(Agent.slug, Agent.name, AgentVersion.id.label("version_id"), AgentVersion.config)
                .join(AgentVersion, AgentVersion.id == Agent.current_version_id)
                .where(Agent.id == agent_id)
            )
        ).one_or_none()
        if row is None:
            raise PrepareRefused(f"agent {agent_id} is not published")
        return row.name, row.version_id, _validated(AgentConfig, row.config, f"agent {row.slug}")
    row = (
        await conn.execute(
            select(Agent.slug, Agent.name, Agent.revision, Agent.draft_config).where(
                Agent.id == agent_id, Agent.archived_at.is_(None)
            )
        )
    ).one_or_none()
    if row is None:
        raise PrepareRefused(f"agent {agent_id} does not exist")
    if row.revision != draft_revision:
        raise PrepareRefused(f"agent {row.slug} draft is at revision {row.revision}")
    return row.name, None, _validated(AgentConfig, row.draft_config, f"agent {row.slug} draft")


def visible_attributes(attrs: Mapping[str, ContactAttributeDef], callee: CalleeContext) -> frozenset[str]:
    """Declared attributes flagged prompt_visible or sensitive, plus undeclared lookup keys (Ruling 14)."""
    declared = {key for key, attr in attrs.items() if attr.prompt_visible or attr.sensitive}
    present = set(callee.attributes).union(*(c.attributes for c in callee.candidates))
    return frozenset(declared | {key for key in present if key not in attrs})


async def prepare_call(
    db: AsyncEngine,
    inputs: CallSetupInputs,
    *,
    env: Env,
    dry_run: bool,
    lookup: LookupClient | None = None,
    contacts: bool = True,
) -> PreparedCall:
    """`contacts=False` (a preview by a principal without contacts:read) neither reads contacts nor looks up."""
    started = lookup.clock() if lookup is not None else time.monotonic()
    # Contact writes on the answer path end by entry + 1.6 s, leaving room for routing and compile under 1.8 s;
    # a dial's writes get 10 s from when they start (its lookup may retry for up to 15.6 s), so a stuck phone lock
    # never parks a dial worker.
    inbound = inputs.direction == "inbound"
    write_by = asyncio.get_running_loop().time() + WRITE_BY_S if inbound and not dry_run else None
    write_s = None if inbound or dry_run else DIAL_WRITE_BY_S
    request, draft = inputs.request, inputs.agent_draft_revision is not None
    if inputs.callee_fixture is not None and not dry_run:
        raise PrepareRefused("callee fixtures are preview-only")
    if draft and (request is None or request.agent is None):
        raise PrepareRefused("a draft call needs an agent")
    async with tenant_tx(db, inputs.tenant_id) as conn:
        setup = await _load_setup(conn, inputs)
    catalog, settings = setup.catalog, setup.settings
    allowed = faults_allowed(env, setup.internal)
    number_warnings: list[str] = []
    faults, override, dropped = _test_overrides(inputs, setup.number, allowed, number_warnings)
    explicit_agent_id, explicit_persona_id = _explicit(catalog, request, draft, inputs.direction)

    if inputs.callee_fixture is not None:
        fixture = inputs.callee_fixture
        resolved = ResolvedCallee(fixture, None, LookupTrace(outcome=fixture.lookup_outcome), None)
    else:
        resolved = await resolve_callee(
            db,
            inputs,
            lookup=lookup,
            target=setup.target,
            defs=catalog.attrs,
            policy=settings.primary_candidate_policy,
            personal_data=settings.personal_data_enabled and contacts,
            hang=bool(faults is not None and faults.lookup_hang),
            dry_run=dry_run,
            deadline=started + lookup_budget(inputs, dry_run=dry_run).total_s,
            write_by=write_by,
            write_s=write_s,
        )
    callee = resolved.callee
    routed = _route(
        RouteInputs(
            direction=inputs.direction,
            number_e164=inputs.to_e164 if inputs.direction == "inbound" else inputs.from_e164,
            number_default_agent_id=None if setup.number is None else setup.number.inbound_default_agent_id,
            campaign=None,
            now=inputs.now,
            callee=callee,
            history=resolved.history,
            lookup=resolved.lookup,
            override=resolved.override,
            explicit_agent_id=explicit_agent_id,
            explicit_persona_id=explicit_persona_id,
            explicit_agent_draft=draft,
        ),
        catalog,
        request,
        inputs.tenant_id,
    )

    async with tenant_tx(db, inputs.tenant_id) as conn:
        agent_name, agent_version_id, agent = await _load_agent(conn, routed.agent_id, inputs.agent_draft_revision)
        persona_id = agent.default_persona_id if draft and explicit_persona_id is None else routed.persona_id
        if (persona := await _published_persona(conn, Persona.id == persona_id)) is None:
            raise PrepareRefused(f"persona {persona_id} is not published")
        ref = agent.turn_profile or setup.platform.default_turn_profile
        profile = await conn.scalar(
            select(TurnProfileRow.config).where(TurnProfileRow.name == ref.name, TurnProfileRow.version == ref.version)
        )
        ready_audio = await load_ready_audio(conn, persona.version_id)

    if inputs.direction != "web" and inputs.direction not in agent.directions:
        raise PrepareRefused(f"agent {agent_name} does not take {inputs.direction} calls")
    if profile is None:
        raise PrepareRefused(f"turn profile {ref.name} v{ref.version} does not exist")

    result = compile_plan(
        CompileInputs(
            call_id=inputs.call_id,
            tenant_id=inputs.tenant_id,
            direction=inputs.direction,
            is_test=inputs.is_test,
            agent_name=agent_name,
            agent_version_id=agent_version_id,
            agent=agent,
            persona_version_id=persona.version_id,
            persona=persona.config,
            brand=settings.brand,
            legal_name=setup.legal_name,
            constants=settings.constants,
            recording_default=settings.recording_default,
            platform=load_platform_texts(),
            turn_profile=_validated(TurnProfile, profile, "turn profile"),
            turn_profile_override=override,
            faults_allowed=allowed,
            faults=faults,
            sonnet5_live_thinking=setup.platform.sonnet5_live_thinking,
            ready_audio=ready_audio,
            now=inputs.now,
            agent_draft_revision=inputs.agent_draft_revision,
            callee=callee,
            request_variables={} if request is None else request.variables,
            tenant_timezone=setup.timezone,
            escalation_phrases=settings.escalation_phrases,
            visible_attributes=visible_attributes(catalog.attrs, callee),
            rule_variables=dict(routed.rule_variables),
            ruleset_version=catalog.ruleset_version,
        )
    )
    compiled = result.compiled
    if not dry_run and len(compiled.call.candidates) != len(callee.candidates):
        raise PrepareRefused("an ambiguous callee's candidates have no contact ids")
    decision = routed.decision
    chosen = decision.chosen.model_copy(
        update={
            "agent_version_id": agent_version_id,
            "persona_version_id": persona.version_id,
            "language": compiled.language.pinned,
        }
    )
    skipped = not contacts and settings.personal_data_enabled and inputs.callee_fixture is None
    if skipped and inputs.direction != "web":
        number_warnings.append("contacts_skipped_in_preview")
    warnings = [*number_warnings, *resolved.warnings, *decision.warnings, *dropped, *result.warnings]
    return PreparedCall(
        callee=callee,
        decision=decision.model_copy(update={"chosen": chosen, "warnings": warnings}),
        compliance=ComplianceSnapshot(
            purpose=compiled.compliance.purpose,
            recording=compiled.compliance.recording,
            disclosure_template_version=compiled.compliance.disclosure_template_version,
        ),
        compiled=compiled,
        config_hash=config_hash(compiled),
    )
