import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.callsetup import PrepareRefused, prepare_call
from kahiye.callsetup.prepare import faults_allowed
from kahiye.contracts import CallRequest, CallSetupInputs, TestCallCreate
from kahiye.core.audit import Actor
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import Agent, AgentVersion, Persona
from kahiye.core.models.runtime import ACTIVE_STATUSES, Call, CallSnapshot
from kahiye.core.models.tenancy import Tenant
from kahiye.core.settings import Settings
from kahiye.core.tokens import TEST_TTL_S, mint_token
from kahiye.core.urls import webrtc_offer_url
from kahiye.postcall import finalise_call, lock_tenant_admission, release_slot, reserve_slot
from kahiye.tenants.settings import TenantSettings


class BrowserCallError(Exception):
    status: int
    code: str

    def __init__(self, message: str, *, status: int, code: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class AgentNotFound(BrowserCallError):
    def __init__(self, message: str = "agent not found") -> None:
        super().__init__(message, status=404, code="agent_not_found")


class PersonaNotFound(BrowserCallError):
    def __init__(self, message: str = "persona not found") -> None:
        super().__init__(message, status=404, code="persona_not_found")


class AgentNotPublished(BrowserCallError):
    def __init__(self, message: str = "the agent has no published version; test the draft or publish it") -> None:
        super().__init__(message, status=422, code="agent_not_published")


class FaultsNotAllowed(BrowserCallError):
    def __init__(self, message: str = "fault injection is not allowed for this tenant here") -> None:
        super().__init__(message, status=422, code="faults_not_allowed")


class TenantSuspended(BrowserCallError):
    def __init__(self, message: str = "this tenant is suspended; calls are not allowed") -> None:
        super().__init__(message, status=403, code="tenant_suspended")


class TenantFrozen(BrowserCallError):
    def __init__(self, message: str = "this tenant is frozen and read-only") -> None:
        super().__init__(message, status=403, code="tenant_frozen")


class TooManyTestCalls(BrowserCallError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status=429, code="test_call_limit")


class CallRefused(BrowserCallError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status=422, code="validation_failed")


class NoCapacity(BrowserCallError):
    def __init__(self, message: str = "no call capacity is free right now") -> None:
        super().__init__(message, status=503, code="capacity")


@dataclass(frozen=True)
class BrowserCallStarted:
    call_id: UUID
    replica: str
    offer_url: str
    expires_at: datetime
    superseded: tuple[UUID, ...] = ()


TEST_CALLS_PER_TENANT = 3
TEST_CALLS_PER_REQUESTER = 1
UNDEFINED_VARIABLE = re.compile(r": vars\.([A-Za-z0-9_]+)\S* is undefined")


def unknown_variable(warning: str, known: Collection[str]) -> bool:
    # vars.* belongs to the callee scope, so the compiler warns on it for a web call even when it is declared
    # or supplied; only a key that is neither is a real mistake in the draft.
    match = UNDEFINED_VARIABLE.search(warning)
    return match is not None and match[1] not in known


async def supersede_unclaimed(conn: AsyncConnection, requester: Actor) -> tuple[UUID, ...]:
    """Ends the requester's own test calls that were never offered (a cancelled start, a busy engine), so a new
    start is not locked out until the reconciler sweeps them; their tokens then get 409 at the engine."""
    unclaimed = select(Call.id).where(
        Call.direction == "web",
        Call.is_test.is_(True),
        Call.status == "answering",
        Call.media_started_at.is_(None),
        Call.requested_by_kind == requester.kind,
        Call.requested_by_id == requester.id,
    )
    ended = []
    for call_id in (await conn.scalars(unclaimed)).all():
        if await finalise_call(
            conn, call_id=call_id, ended_reason="other", source="superseded", from_statuses=("answering",)
        ):
            await release_slot(conn, call_id, "unclaimed")
            ended.append(call_id)
    return tuple(ended)


async def start_browser_call(
    db: AsyncEngine, settings: Settings, *, tenant_id: UUID, requester: Actor, body: TestCallCreate, now: datetime
) -> BrowserCallStarted:
    async with tenant_tx(db, tenant_id) as conn:
        agent = (
            await conn.execute(
                select(Agent.slug, Agent.revision, Agent.current_version_id, Agent.draft_config).where(
                    Agent.id == body.agent_id, Agent.archived_at.is_(None)
                )
            )
        ).one_or_none()
        if agent is None:
            raise AgentNotFound
        persona_slug = None
        if body.persona_id is not None:
            persona_slug = await conn.scalar(
                select(Persona.slug).where(Persona.id == body.persona_id, Persona.archived_at.is_(None))
            )
            if persona_slug is None:
                raise PersonaNotFound
        status, internal = (
            await conn.execute(select(Tenant.status, Tenant.internal).where(Tenant.id == tenant_id))
        ).one()
        config = agent.draft_config
        if not body.draft and agent.current_version_id is not None:
            config = await conn.scalar(select(AgentVersion.config).where(AgentVersion.id == agent.current_version_id))
        declared = {v["key"] for v in (config or {}).get("variables", [])}
    if status == "frozen":
        raise TenantFrozen
    if status == "suspended":
        raise TenantSuspended
    if body.faults is not None and not faults_allowed(settings.env, internal):
        raise FaultsNotAllowed
    if not body.draft and agent.current_version_id is None:
        raise AgentNotPublished

    call_id = new_id()
    request = CallRequest(
        source="test_call",
        agent=agent.slug,
        persona=persona_slug,
        variables=dict(body.variables),
        faults=body.faults,
        narrowband=body.narrowband,
    )
    try:
        prepared = await prepare_call(
            db,
            CallSetupInputs(
                tenant_id=tenant_id,
                direction="web",
                is_test=True,
                call_id=call_id,
                request=request,
                agent_draft_revision=agent.revision if body.draft else None,
                now=now,
                lookup_budget_ms=1500,
                retries=0,
            ),
            env=settings.env,
            dry_run=False,
        )
    except PrepareRefused as err:
        raise CallRefused(str(err)) from err
    known = declared | body.variables.keys()
    if unknown := [w for w in prepared.decision.warnings if unknown_variable(w, known)]:
        raise CallRefused("; ".join(unknown))
    compiled = prepared.compiled

    async with tenant_tx(db, tenant_id) as conn:
        await lock_tenant_admission(conn, tenant_id)
        superseded = await supersede_unclaimed(conn, requester)
        tenant_settings = TenantSettings.model_validate(
            await conn.scalar(select(Tenant.settings).where(Tenant.id == tenant_id))
        )
        limit = tenant_settings.limits.max_concurrent_calls
        active = select(func.count()).select_from(Call).where(Call.status.in_(ACTIVE_STATUSES))
        if limit is not None and (await conn.scalar(active) or 0) >= limit:
            raise NoCapacity
        testing = active.where(Call.direction == "web")
        if (await conn.scalar(testing) or 0) >= TEST_CALLS_PER_TENANT:
            raise TooManyTestCalls(f"this tenant already has {TEST_CALLS_PER_TENANT} test calls running; end one first")
        mine = testing.where(Call.requested_by_kind == requester.kind, Call.requested_by_id == requester.id)
        if (await conn.scalar(mine) or 0) >= TEST_CALLS_PER_REQUESTER:
            raise TooManyTestCalls("you already have a test call running; end it first")
        if (replica := await reserve_slot(conn, call_id, tenant_id, "web")) is None:
            raise NoCapacity
        await conn.execute(
            insert(Call).values(
                id=call_id,
                tenant_id=tenant_id,
                direction="web",
                status="answering",
                is_test=True,
                engine_replica=replica,
                request=request.model_dump(mode="json", exclude_none=True),
                agent_version_id=compiled.versions.agent_version_id,
                agent_draft_revision=agent.revision if body.draft else None,
                persona_version_id=compiled.versions.persona_version_id,
                contact_id=prepared.callee.contact_id,
                requested_by_kind=requester.kind,
                requested_by_id=requester.id,
                answered_at=now,
                routing_trace=prepared.decision.model_dump(mode="json"),
                compliance_snapshot=prepared.compliance.model_dump(mode="json"),
            )
        )
        await conn.execute(
            insert(CallSnapshot).values(
                call_id=call_id,
                tenant_id=tenant_id,
                compiled=compiled.model_dump(mode="json"),
                config_hash=prepared.config_hash,
                plan_schema_version=compiled.plan_schema_version,
            )
        )
    token = mint_token(
        settings, call_id=call_id, tenant_id=tenant_id, purpose="test", ttl_s=TEST_TTL_S, now=now.timestamp()
    )
    return BrowserCallStarted(
        call_id=call_id,
        replica=replica,
        offer_url=webrtc_offer_url(settings, replica, token),
        expires_at=now + timedelta(seconds=TEST_TTL_S),
        superseded=superseded,
    )
