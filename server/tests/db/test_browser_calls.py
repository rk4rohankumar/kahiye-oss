import asyncio
from datetime import UTC, datetime
from typing import Any, LiteralString
from uuid import UUID, uuid4

import psycopg
import pytest
from engine_harness import engine_settings
from factories import heartbeat, insert_phone_number
from sqlalchemy import func, select, update

from kahiye.contracts import TestCallCreate
from kahiye.core.audit import Actor
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import Agent, Persona
from kahiye.core.models.runtime import Call
from kahiye.core.models.tenancy import Tenant
from kahiye.core.tokens import verify_token
from kahiye.tenants import browser_calls, configs
from kahiye.tenants.browser_calls import (
    TEST_CALLS_PER_TENANT,
    AgentNotFound,
    AgentNotPublished,
    CallRefused,
    FaultsNotAllowed,
    NoCapacity,
    PersonaNotFound,
    TenantFrozen,
    TenantSuspended,
    TooManyTestCalls,
    start_browser_call,
)
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantLimits, TenantSettings

NOW = datetime.now(UTC)
USER = Actor("user", UUID("0199a6f0-0000-7000-8000-000000000077"))


async def tenant(engine, *, internal: bool = False, limits: TenantLimits | None = None) -> TenantIds:
    return await create_tenant(
        engine,
        slug=f"t{uuid4().hex[:10]}",
        legal_name="Demo",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=internal,
        tenant_settings=TenantSettings(limits=limits or TenantLimits()),
    )


def rows(pg, query: LiteralString, *args) -> list[tuple]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(query, args).fetchall()


async def start(engine, pg, ids: TenantIds, *, requester: Actor = USER, **body: Any):
    return await start_browser_call(
        engine,
        engine_settings(pg),
        tenant_id=ids.tenant_id,
        requester=requester,
        body=TestCallCreate.model_validate({"agent_id": ids.agent_id} | body),
        now=NOW,
    )


def someone() -> Actor:
    return Actor("user", uuid4())


async def load_call(engine, ids: TenantIds, call_id: UUID):
    async with tenant_tx(engine, ids.tenant_id) as conn:
        return (await conn.execute(select(Call).where(Call.id == call_id))).one()


async def test_draft_test_call_persists_an_answering_web_row(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    started = await start(rw_engine, pg, ids)
    row = await load_call(rw_engine, ids, started.call_id)
    assert (row.direction, row.is_test, row.status) == ("web", True, "answering")
    assert row.agent_version_id is None
    assert row.agent_draft_revision == 1
    assert row.engine_replica == "local"
    assert (row.phone_number_id, row.from_e164, row.to_e164, row.carrier_call_id) == (None, None, None, None)
    assert row.request == {"source": "test_call", "agent": "starter", "variables": {}, "narrowband": True}
    assert row.answered_at == NOW
    assert row.routing_trace is not None
    assert row.compliance_snapshot is not None
    assert rows(pg, "select count(*) from app.call_snapshots where call_id = %s", started.call_id) == [(1,)]
    assert rows(pg, "select direction, replica_id from app.engine_slots where released_at is null") == [
        ("web", "local")
    ]
    token = started.offer_url.removeprefix("http://127.0.0.1:8101/webrtc/local/offer?token=")
    assert started.offer_url == "http://127.0.0.1:8101/webrtc/local/offer?token=" + token
    claims = verify_token(engine_settings(pg), token, purpose="test", now=NOW.timestamp())
    assert (claims.call_id, claims.tenant_id) == (started.call_id, ids.tenant_id)
    assert started.replica == "local"
    assert (started.expires_at - NOW).total_seconds() == 300


async def test_published_test_call_records_the_version(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    started = await start(rw_engine, pg, ids, draft=False)
    row = await load_call(rw_engine, ids, started.call_id)
    assert row.agent_version_id == ids.agent_version_id
    assert row.agent_draft_revision is None
    assert row.persona_version_id == ids.persona_version_id


async def test_unpublished_agent_cannot_take_a_published_test_call(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        draft = (await conn.scalar(select(Agent.draft_config).where(Agent.id == ids.agent_id))) or {}
    created = await configs.create(
        rw_engine, ids.tenant_id, "agent", slug="fresh", name="Fresh", config=draft, actor=USER
    )
    with pytest.raises(AgentNotPublished) as raised:
        await start(rw_engine, pg, ids, agent_id=created.id, draft=False)
    assert (raised.value.status, raised.value.code) == (422, "agent_not_published")
    assert rows(pg, "select count(*) from app.calls") == [(0,)]
    assert rows(pg, "select count(*) from app.engine_slots") == [(0,)]


async def test_requester_is_recorded(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    started = await start(rw_engine, pg, ids)
    row = await load_call(rw_engine, ids, started.call_id)
    assert (row.requested_by_kind, row.requested_by_id) == ("user", USER.id)


async def test_faults_refused_before_anything_is_written(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    staging = engine_settings(pg).model_copy(update={"env": "staging"})
    body = TestCallCreate.model_validate({"agent_id": ids.agent_id, "faults": {"lookup_hang": True}})
    with pytest.raises(FaultsNotAllowed) as raised:
        await start_browser_call(rw_engine, staging, tenant_id=ids.tenant_id, requester=USER, body=body, now=NOW)
    assert (raised.value.status, raised.value.code) == (422, "faults_not_allowed")
    assert rows(pg, "select count(*) from app.calls") == [(0,)]
    assert rows(pg, "select count(*) from app.engine_slots") == [(0,)]


async def test_no_free_slot_writes_nothing(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=1)
    await start(rw_engine, pg, ids)
    with pytest.raises(NoCapacity) as raised:
        await start(rw_engine, pg, ids, requester=someone())
    assert (raised.value.status, raised.value.code) == (503, "capacity")
    assert rows(pg, "select count(*) from app.calls") == [(1,)]
    assert rows(pg, "select count(*) from app.engine_slots where released_at is null") == [(1,)]


async def test_web_never_takes_the_inbound_reserve(rw_engine, pg):
    ids, other = await tenant(rw_engine), await tenant(rw_engine)
    await insert_phone_number(rw_engine, ids.tenant_id, e164="+919000000001", inbound_reserve_slots=2)
    await heartbeat(rw_engine, "local", cap=6)
    for owner in (ids, ids, other, other):
        await start(rw_engine, pg, owner, requester=someone())
    with pytest.raises(NoCapacity):
        await start(rw_engine, pg, other, requester=someone())
    assert rows(pg, "select count(*) from app.engine_slots where released_at is null") == [(4,)]


async def test_two_test_calls_hold_two_slots(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    first, second = await start(rw_engine, pg, ids), await start(rw_engine, pg, ids, requester=someone())
    assert first.call_id != second.call_id
    assert first.offer_url != second.offer_url
    assert rows(pg, "select count(*) from app.engine_slots where released_at is null") == [(2,)]


async def test_concurrent_starts_cannot_exceed_the_tenant_limit(rw_engine, pg):
    ids = await tenant(rw_engine, limits=TenantLimits(max_concurrent_calls=2))
    await heartbeat(rw_engine, "local", cap=8)
    starts = (start(rw_engine, pg, ids, requester=someone()) for _ in range(5))
    results = await asyncio.gather(*starts, return_exceptions=True)
    assert sum(not isinstance(r, Exception) for r in results) == 2
    assert all(isinstance(r, NoCapacity) for r in results if isinstance(r, Exception))
    assert rows(pg, "select count(*) from app.calls") == [(2,)]
    assert rows(pg, "select count(*) from app.engine_slots where released_at is null") == [(2,)]


async def test_draft_that_does_not_compile_is_validation_failed(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        draft = (await conn.scalar(select(Agent.draft_config).where(Agent.id == ids.agent_id))) or {}
        await conn.execute(
            update(Agent)
            .where(Agent.id == ids.agent_id)
            .values(draft_config=draft | {"instructions": "Hello {{ vars.nope }}."})
        )
    with pytest.raises(CallRefused) as raised:
        await start(rw_engine, pg, ids)
    assert (raised.value.status, raised.value.code) == (422, "validation_failed")
    assert "nope" in str(raised.value)
    assert rows(pg, "select count(*) from app.calls") == [(0,)]
    assert rows(pg, "select count(*) from app.engine_slots") == [(0,)]


async def test_foreign_tenant_agent_is_not_found(rw_engine, pg):
    mine, theirs = await tenant(rw_engine), await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    with pytest.raises(AgentNotFound) as raised:
        await start(rw_engine, pg, mine, agent_id=theirs.agent_id)
    assert (raised.value.status, raised.value.code) == (404, "agent_not_found")


async def test_unknown_persona_is_not_found(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    with pytest.raises(PersonaNotFound):
        await start(rw_engine, pg, ids, persona_id=new_id())


async def test_module_exports_the_error_family():
    assert issubclass(browser_calls.NoCapacity, browser_calls.BrowserCallError)


async def set_draft(engine, ids: TenantIds, **fields: Any) -> None:
    async with tenant_tx(engine, ids.tenant_id) as conn:
        draft = (await conn.scalar(select(Agent.draft_config).where(Agent.id == ids.agent_id))) or {}
        await conn.execute(update(Agent).where(Agent.id == ids.agent_id).values(draft_config=draft | fields))


async def test_declared_variable_with_default_starts_fine(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    await set_draft(
        rw_engine,
        ids,
        instructions="Plan {{ vars.plan }}.",
        variables=[{"key": "plan", "type": "string", "default": "basic"}],
    )
    started = await start(rw_engine, pg, ids)
    assert (await load_call(rw_engine, ids, started.call_id)).status == "answering"


async def test_variable_supplied_in_the_body_starts_fine(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    await set_draft(rw_engine, ids, instructions="Plan {{ vars.plan }}.")
    started = await start(rw_engine, pg, ids, variables={"plan": "gold"})
    assert (await load_call(rw_engine, ids, started.call_id)).status == "answering"


async def test_undeclared_unsupplied_variable_is_refused(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    await set_draft(rw_engine, ids, instructions="Plan {{ vars.plan }}.")
    with pytest.raises(CallRefused, match="plan"):
        await start(rw_engine, pg, ids)


@pytest.mark.parametrize("status", ["suspended", "frozen"])
async def test_suspended_tenant_is_refused(rw_engine, pg, status):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        await conn.execute(update(Tenant).values(status=status))
    with pytest.raises(TenantSuspended if status == "suspended" else TenantFrozen) as raised:
        await start(rw_engine, pg, ids)
    assert (raised.value.status, raised.value.code) == (403, f"tenant_{status}")
    assert rows(pg, "select count(*) from app.calls") == [(0,)]
    assert rows(pg, "select count(*) from app.engine_slots") == [(0,)]


async def test_archived_persona_is_not_found(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        await conn.execute(update(Persona).where(Persona.id == ids.persona_id).values(archived_at=func.now()))
    with pytest.raises(PersonaNotFound):
        await start(rw_engine, pg, ids, persona_id=ids.persona_id)


async def test_a_new_test_call_supersedes_the_requesters_unclaimed_one(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=8)
    other = someone()
    theirs = await start(rw_engine, pg, ids, requester=other)
    first = await start(rw_engine, pg, ids)
    second = await start(rw_engine, pg, ids)
    assert second.superseded == (first.call_id,) and first.superseded == ()
    old = await load_call(rw_engine, ids, first.call_id)
    assert (old.status, old.ended_reason, old.post_call_status) == ("ended", "other", "pending")
    assert rows(
        pg, "select payload from app.call_events where call_id = %s and type = 'call_ended'", first.call_id
    ) == [({"ended_reason": "other", "source": "superseded"},)]
    assert rows(pg, "select release_reason from app.engine_slots where call_id = %s", first.call_id) == [("unclaimed",)]
    assert (await load_call(rw_engine, ids, theirs.call_id)).status == "answering"
    assert (await load_call(rw_engine, ids, second.call_id)).status == "answering"


async def test_a_requester_with_a_claimed_test_call_is_refused(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=8)
    first = await start(rw_engine, pg, ids)
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        await conn.execute(
            update(Call).where(Call.id == first.call_id).values(status="in_progress", media_started_at=func.now())
        )
    with pytest.raises(TooManyTestCalls) as raised:
        await start(rw_engine, pg, ids)
    assert (raised.value.status, raised.value.code) == (429, "test_call_limit")
    assert (await load_call(rw_engine, ids, first.call_id)).status == "in_progress"
    key = Actor("api_key", UUID("0199a6f0-0000-7000-8000-000000000099"))
    assert await start(rw_engine, pg, ids, requester=key)
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        await conn.execute(update(Call).where(Call.id == first.call_id).values(status="ended"))
    assert await start(rw_engine, pg, ids)


async def test_a_tenant_runs_at_most_three_test_calls(rw_engine, pg):
    ids = await tenant(rw_engine)
    await heartbeat(rw_engine, "local", cap=8)
    users = [someone() for _ in range(4)]

    async def by(user: Actor):
        return await start_browser_call(
            rw_engine,
            engine_settings(pg),
            tenant_id=ids.tenant_id,
            requester=user,
            body=TestCallCreate(agent_id=ids.agent_id),
            now=NOW,
        )

    for user in users[:TEST_CALLS_PER_TENANT]:
        await by(user)
    with pytest.raises(TooManyTestCalls) as raised:
        await by(users[3])
    assert (raised.value.status, raised.value.code) == (429, "test_call_limit")
    assert rows(pg, "select count(*) from app.calls where tenant_id = %s", ids.tenant_id) == [(3,)]
    assert rows(pg, "select count(*) from app.engine_slots where released_at is null") == [(3,)]
