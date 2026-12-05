"""§14.6 fake-Plivo scenarios for callee data and routing: inbound matched, unknown and ambiguous callers, a lookup
timeout, lookup overrides and simulator parity. The tenant lookup is examples/lookup-server, served in process
through respx on the stub resolver's pinned address; nothing leaves the machine."""

import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import procrastinate
import pytest
import respx
from api_harness import make_api_deps
from callee_world import LOOKUP_URL, PINNED_URL, add_rule, contacts, declare, gate_on, premium_rule, upload
from engine_harness import (
    SeededTenant,
    engine_deps,
    engine_settings,
    mount_example_lookup,
    seed_inbound_tenant,
    stub_resolver,
)
from factories import PLIVO_AUTH_ID, ensure_bucket
from live_server import serve
from pipecat_strict import PIPECAT_STRICT
from plivo_sim import BriefSpeech, PlivoSim, events, say, the_call, until, until_playing, until_quiet, until_row
from routing_parity import comparable
from routing_world import agent_json, open_jobs, publish
from sqlalchemy import select, update

from kahiye.api.app import create_app as create_api_app
from kahiye.audio import prerender_tenant
from kahiye.callee.conformance import CaseResult, ConformanceReport
from kahiye.contracts.integrationsapi import LookupIntegrationPut
from kahiye.core.audit import SYSTEM
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.config import Agent, Persona
from kahiye.core.models.runtime import Call, CallSnapshot, Contact
from kahiye.core.models.telephony import PhoneNumber
from kahiye.engine.app import create_app
from kahiye.engine.deps import EngineDeps
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeTurn
from kahiye.engine.replica import replica_running
from kahiye.telephony.plivo.applications import PLIVO_API_BASE
from kahiye.tenants.api_keys import create_api_key
from kahiye.tenants.integrations import mark_conformance, put_lookup

pytestmark = PIPECAT_STRICT
KMS = LocalKms(bytes(range(32)))
NUMBER = "+919000000010"
CALL_UUID = "00000000-0000-4000-8000-000000000001"
WARM_UP_UUID = "00000000-0000-4000-8000-000000000002"
RECORDINGS = "kahiye-test-fake-plivo-routing"
# examples/lookup-server's directory: …001 matched (segment premium), …002 two candidates, …003 override to
# "screener", …004 override to an unknown slug; anything else is unmatched.
MATCHED, AMBIGUOUS, OVERRIDE, BAD_OVERRIDE, UNKNOWN = (f"+91900000000{n}" for n in range(1, 6))


@dataclass(frozen=True)
class World:
    tenant: SeededTenant
    default_version: UUID
    premium_version: UUID
    screener_version: UUID


@dataclass
class Live:
    deps: EngineDeps
    sim: PlivoSim
    lookups: respx.Route
    router: respx.MockRouter

    def use(self, script: FakeScript) -> None:
        self.deps.providers = FakeProviders(script)

    async def answer(self, caller: str) -> httpx.Response:
        response = await self.sim.answer(CALL_UUID, from_=caller.removeprefix("+"), to=NUMBER.removeprefix("+"))
        assert response.status_code == 200, response.text
        return response


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    async for app in open_jobs(pg.app_rw_dsn):
        yield app


@pytest.fixture
async def world(rw_engine, jobs, monkeypatch) -> World:
    tenant = await seed_inbound_tenant(rw_engine, KMS, number=NUMBER)
    tenant_id = tenant.tenant_id
    await gate_on(rw_engine, tenant_id)
    await declare(rw_engine, tenant_id, "segment", prompt_visible=True)
    view, _ = await put_lookup(rw_engine, KMS, tenant_id, SYSTEM, LookupIntegrationPut(url=LOOKUP_URL))
    await mark_conformance(rw_engine, tenant_id, view.id, ConformanceReport([CaseResult("unmatched", True, "ok")]))
    assert view.signing_secret is not None
    monkeypatch.setenv("LOOKUP_SIGNING_SECRET", view.signing_secret)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        persona_id = await conn.scalar(select(Persona.id))
        number_default = await conn.scalar(select(PhoneNumber.inbound_default_agent_id))
    assert persona_id is not None and number_default is None
    premium = await publish(rw_engine, jobs, tenant_id, "agent", "premium", agent_json(persona_id))
    screener = await publish(rw_engine, jobs, tenant_id, "agent", "screener", agent_json(persona_id))
    await add_rule(rw_engine, tenant_id, premium_rule(), premium)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        versions = {
            agent_id: version for agent_id, version in await conn.execute(select(Agent.id, Agent.current_version_id))
        }
    premium_version, screener_version = versions[premium], versions[screener]
    assert premium_version is not None and screener_version is not None
    return World(tenant, tenant.agent_version_id, premium_version, screener_version)


@asynccontextmanager
async def live_engine(pg, minio, tenant: SeededTenant, **overrides: Any) -> AsyncIterator[Live]:
    with respx.mock(assert_all_called=False) as router:
        router.route(host="127.0.0.1").pass_through()
        router.delete(url__regex=rf"^{PLIVO_API_BASE}/v1/Account/{PLIVO_AUTH_ID}/Call/[0-9a-f-]+/$").respond(204)
        lookups = mount_example_lookup(router, PINNED_URL)
        settings = engine_settings(pg, minio, replica_id="h1a", bucket_recordings=RECORDINGS)
        for bucket in ("audio_cache", "recordings"):
            ensure_bucket(settings, bucket)
        async with AsyncExitStack() as stack:
            deps = await stack.enter_async_context(engine_deps(settings, stub_lookup=True, **overrides))
            await stack.enter_async_context(replica_running(deps))
            port = await stack.enter_async_context(serve(create_app(settings, deps=deps)))
            await prerender_tenant(deps.db, deps.storage, BriefSpeech(), tenant.tenant_id)

            async def ready() -> bool:
                return deps.replica.state == "ready"

            await until(ready)
            sim = PlivoSim({"h1a": port})
            stack.push_async_callback(sim.aclose)
            yield Live(deps, sim, lookups, router)


@pytest.fixture
async def live(pg, minio, world) -> AsyncIterator[Live]:
    async with live_engine(pg, minio, world.tenant) as live:
        yield live


async def stored(rw_engine, tenant: SeededTenant) -> dict[str | None, Any]:
    return {contact.external_id: contact for contact in await contacts(rw_engine, tenant.tenant_id)}


async def test_inbound_matched_caller_routes_by_rule(rw_engine, world, live):
    await live.answer(MATCHED)
    row = await the_call(rw_engine, world.tenant)
    [contact] = (await stored(rw_engine, world.tenant)).values()
    assert (contact.external_id, contact.source, contact.phone_e164) == ("demo-1", "lookup", MATCHED)
    assert contact.attributes == {"segment": "premium"}
    assert row.contact_id == contact.id
    trace = row.routing_trace
    assert (trace["lookup"]["outcome"], trace["chosen"]["source"], trace["chosen"]["rank"]) == ("matched", "rule", 3)
    assert row.agent_version_id == world.premium_version
    assert live.lookups.call_count == 1


async def test_inbound_unknown_caller_binds_a_placeholder(rw_engine, world, live):
    await live.answer(UNKNOWN)
    row = await the_call(rw_engine, world.tenant)
    [placeholder] = await contacts(rw_engine, world.tenant.tenant_id)
    assert (placeholder.source, placeholder.phone_e164, placeholder.external_id) == ("unknown", UNKNOWN, None)
    assert row.contact_id == placeholder.id
    trace = row.routing_trace
    assert (trace["lookup"]["outcome"], trace["chosen"]["source"]) == ("unmatched", "tenant_default")
    assert row.agent_version_id == world.default_version
    assert live.lookups.call_count == 1


async def test_inbound_ambiguous_runs_the_identity_node_and_binds(rw_engine, world, live):
    live.use(
        FakeScript(
            transcripts=["haan bataiye"],
            replies=[FakeTurn(tool=("identity_confirmed", {"candidate": 2})), FakeTurn("ji, bataiye.")],
        )
    )
    answer = await live.answer(AMBIGUOUS)
    row = await the_call(rw_engine, world.tenant)
    candidates = await stored(rw_engine, world.tenant)
    assert set(candidates) == {"demo-2a", "demo-2b"}
    assert {c.source for c in candidates.values()} == {"lookup"}
    assert row.contact_id is None
    assert row.routing_trace["lookup"]["outcome"] == "ambiguous"
    assert [c["contact_id"] for c in row.routing_trace["candidates"]] == [
        str(candidates["demo-2a"].id),
        str(candidates["demo-2b"].id),
    ]
    async with tenant_tx(rw_engine, world.tenant.tenant_id) as conn:
        compiled = await conn.scalar(select(CallSnapshot.compiled))
    assert compiled is not None and compiled["flow"]["initial_node"] == "verify_identity"

    _, path = live.sim.stream_url(answer.text)
    sock = await live.sim.connect(path)
    await sock.send_start(CALL_UUID)
    await until_playing(sock, 0)
    await until_quiet(sock)
    await say(sock, "haan_bataiye")
    bound = await until_row(rw_engine, world.tenant, lambda row: row.contact_id is not None)
    await sock.close()
    await until_row(rw_engine, world.tenant, lambda row: row.status == "ended")

    demo_2b = candidates["demo-2b"].id
    assert bound.contact_id == demo_2b
    assert bound.agent_version_id == row.agent_version_id
    confirmed = [payload for kind, payload in await events(rw_engine, world.tenant) if kind == "identity_confirmed"]
    assert confirmed == [{"candidate": 2, "contact_id": str(demo_2b)}]


async def test_lookup_timeout_reaches_default_within_1_8_s(rw_engine, world, live):
    # A warm-up answer first, so the timed one measures the answer path rather than first-request start-up.
    warm_up = await live.sim.answer(WARM_UP_UUID, from_=UNKNOWN.removeprefix("+"), to=NUMBER.removeprefix("+"))
    assert warm_up.status_code == 200, warm_up.text
    async with tenant_tx(rw_engine, world.tenant.tenant_id) as conn:
        number = PhoneNumber.id == world.tenant.phone_number_id
        await conn.execute(update(PhoneNumber).where(number).values(test_faults={"lookup_hang": True}))
    started = time.monotonic()
    answer = await live.answer(MATCHED)
    elapsed = time.monotonic() - started
    assert elapsed < 1.8
    assert "<Stream" in answer.text and "<Hangup" not in answer.text
    async with tenant_tx(rw_engine, world.tenant.tenant_id) as conn:
        row = (await conn.execute(select(Call).where(Call.carrier_call_id == CALL_UUID))).one()
    trace = row.routing_trace
    assert (trace["lookup"]["outcome"], trace["chosen"]["source"]) == ("timeout", "tenant_default")
    assert trace["lookup"]["latency_ms"] >= 1000
    assert row.agent_version_id == world.default_version
    assert row.status == "answering"
    # The lookup never answered, so demo-1 is not stored: the caller is unknown and gets a placeholder (§6.1 step 4).
    [placeholder] = [c for c in await contacts(rw_engine, world.tenant.tenant_id) if c.phone_e164 == MATCHED]
    assert (placeholder.source, placeholder.external_id) == ("unknown", None)
    assert row.contact_id == placeholder.id


async def test_lookup_override_reaches_the_override_agent(rw_engine, world, live):
    await live.answer(OVERRIDE)
    row = await the_call(rw_engine, world.tenant)
    trace = row.routing_trace
    assert (trace["chosen"]["source"], trace["chosen"]["rank"]) == ("lookup_override", 2)
    assert (trace["override"]["requested"], trace["override"]["applied"]) == ({"agent": "screener"}, True)
    assert row.agent_version_id == world.screener_version
    [contact] = await contacts(rw_engine, world.tenant.tenant_id)
    assert (contact.external_id, row.contact_id) == ("demo-3", contact.id)


async def test_unknown_override_slug_is_rejected_and_traced(rw_engine, world, live):
    await live.answer(BAD_OVERRIDE)
    row = await the_call(rw_engine, world.tenant)
    trace = row.routing_trace
    assert trace["override"] == {
        "requested": {"agent": "no_such_agent"},
        "applied": False,
        "rejected_reason": "unknown_agent",
    }
    assert "override_rejected" in trace["warnings"]
    assert trace["chosen"]["source"] == "tenant_default"
    assert row.agent_version_id == world.default_version


async def simulate_then_answer(pg, rw_engine, auth_engine, jobs, world, minio, at: datetime) -> tuple[dict, Any]:
    """The simulator runs first: finalize bumps the caller's history (A45). Both see the same caller, number, time
    and lookup response; returns the preview's trace and the live call row."""
    async with live_engine(pg, minio, world.tenant, clock=lambda: at) as live:
        key = await create_api_key(
            rw_engine, world.tenant.tenant_id, name="sim", scopes=("config:write", "read"), env="test"
        )
        api = make_api_deps(
            pg, rw_engine, auth_engine, jobs, settings=live.deps.settings, clock=lambda: at, safe_resolve=stub_resolver
        )
        transport = httpx.ASGITransport(create_api_app(api.settings, deps=api))
        before = await contacts(rw_engine, world.tenant.tenant_id)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            response = await client.post(
                "/v1/preview/call",
                json={
                    "direction": "inbound",
                    "phone_number_id": str(world.tenant.phone_number_id),
                    "from_e164": MATCHED,
                    "to_e164": NUMBER,
                    "live_lookup": True,
                    "at": at.isoformat(),
                },
                headers={"Authorization": f"Bearer {key.token}"},
            )
        assert response.status_code == 200, response.text
        assert await contacts(rw_engine, world.tenant.tenant_id) == before, "a preview stores nothing"
        await live.answer(MATCHED)
        assert live.lookups.call_count == 2
    return response.json()["routing_trace"], await the_call(rw_engine, world.tenant)


async def test_simulator_matches_the_live_trace(pg, rw_engine, auth_engine, jobs, world, minio):
    """After the live call the caller is a stored contact too (callee.source "both"), so the preview runs first."""
    preview, row = await simulate_then_answer(pg, rw_engine, auth_engine, jobs, world, minio, datetime.now(UTC))
    assert (preview["chosen"]["source"], preview["lookup"]["outcome"]) == ("rule", "matched")
    assert preview["inputs_preview"]["callee.source"] == "lookup"
    assert comparable(preview) == comparable(row.routing_trace)


async def test_simulator_matches_the_live_trace_for_a_stored_repeat_caller(
    pg, rw_engine, auth_engine, jobs, world, minio
):
    """A stored caller with history whom the lookup also matches (callee.source "both"); the rule reads only
    callee.attributes, never contact.*."""
    at = datetime.now(UTC)
    tenant_id = world.tenant.tenant_id
    contact_id = await upload(rw_engine, tenant_id, MATCHED, external_id="demo-1", attributes={"segment": "premium"})
    async with tenant_tx(rw_engine, tenant_id) as conn:
        await conn.execute(
            update(Contact).where(Contact.id == contact_id).values(calls_count=3, last_called_at=at - timedelta(days=2))
        )
    preview, row = await simulate_then_answer(pg, rw_engine, auth_engine, jobs, world, minio, at)
    assert (preview["chosen"]["source"], preview["lookup"]["outcome"]) == ("rule", "matched")
    assert (preview["inputs_preview"]["callee.source"], preview["inputs_preview"]["contact.calls_count"]) == ("both", 3)
    assert comparable(preview) == comparable(row.routing_trace)
    assert row.contact_id == contact_id


async def test_simulator_matches_the_live_trace_for_an_ext_less_upload(pg, rw_engine, auth_engine, jobs, world, minio):
    """The phone's one uploaded contact has no external_id: the lookup match lands on it (source "both")."""
    at = datetime.now(UTC)
    tenant_id = world.tenant.tenant_id
    contact_id = await upload(rw_engine, tenant_id, MATCHED, attributes={"segment": "premium"})
    async with tenant_tx(rw_engine, tenant_id) as conn:
        await conn.execute(update(Contact).where(Contact.id == contact_id).values(calls_count=2))
    preview, row = await simulate_then_answer(pg, rw_engine, auth_engine, jobs, world, minio, at)
    assert (preview["inputs_preview"]["callee.source"], preview["inputs_preview"]["contact.calls_count"]) == ("both", 2)
    assert comparable(preview) == comparable(row.routing_trace)
    [contact] = await contacts(rw_engine, tenant_id)
    assert (contact.id, contact.external_id, row.contact_id) == (contact_id, "demo-1", contact_id)
