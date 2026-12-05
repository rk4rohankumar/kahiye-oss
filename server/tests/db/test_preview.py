from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import procrastinate
import psycopg
import pytest
import respx
from api_harness import make_api_deps
from callee_world import (
    PINNED_URL,
    add_rule,
    configure_lookup,
    contacts,
    declare,
    gate_on,
    lookup_client,
    pinned,
    premium_rule,
    upload,
)
from factories import insert_phone_number
from psycopg import sql
from routing_parity import comparable

from kahiye.api.app import create_app
from kahiye.callsetup import prepare_call
from kahiye.compiler import load_platform_texts
from kahiye.contracts import CallSetupInputs, CompiledCall, TurnProfileRef, config_hash
from kahiye.core.audit import SYSTEM
from kahiye.core.ids import new_id
from kahiye.jobs import app as jobs_app
from kahiye.tenants import configs
from kahiye.tenants.api_keys import create_api_key
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import starter_agent

NOW = datetime(2026, 10, 10, 10, 0, tzinfo=UTC)


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


@pytest.fixture
async def client(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[httpx.AsyncClient]:
    deps = make_api_deps(pg, rw_engine, auth_engine, jobs, clock=lambda: NOW, safe_resolve=pinned)
    transport = httpx.ASGITransport(create_app(deps.settings, deps=deps))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        yield client


@pytest.fixture
async def tenant(rw_engine) -> TenantIds:
    return await create_tenant(
        rw_engine,
        slug="acme",
        legal_name="Acme Pvt Ltd",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(brand={"hi-IN": "Acme"}),
    )


@pytest.fixture
async def headers(rw_engine, tenant) -> dict[str, str]:
    """config:write plus read (which carries contacts:read): previews may read stored contacts."""
    key = await create_api_key(rw_engine, tenant.tenant_id, name="test", scopes=("config:write", "read"), env="test")
    return {"Authorization": f"Bearer {key.token}"}


@pytest.fixture
async def config_only(rw_engine, tenant) -> dict[str, str]:
    key = await create_api_key(rw_engine, tenant.tenant_id, name="cfg", scopes=("config:write",), env="test")
    return {"Authorization": f"Bearer {key.token}"}


async def inbound(rw_engine, tenant: TenantIds, **fields: Any) -> dict[str, Any]:
    number_id = await insert_phone_number(rw_engine, tenant.tenant_id, e164="+919000000001")
    return {
        "direction": "inbound",
        "phone_number_id": str(number_id),
        "from_e164": "+919000000002",
        "to_e164": "+919000000001",
    } | fields


def agent_config(tenant: TenantIds, **fields: Any) -> dict[str, Any]:
    agent = starter_agent(
        persona_id=tenant.persona_id, locale="hi-IN", turn_profile=TurnProfileRef(name="pstn_c", version=1)
    )
    return agent.model_dump(mode="json") | fields


def previewed(pg) -> list[dict[str, Any]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        rows = conn.execute("select after from app.audit_log where action = 'contacts.previewed' order by id")
        return [after for (after,) in rows.fetchall()]


def row_counts(pg, *, audit: bool = True) -> dict[str, int]:
    """Row counts per table; audit=False leaves out audit_log (a preview that shows callee data audits it)."""
    with psycopg.connect(pg.superuser_dsn) as conn:
        tables = conn.execute("select tablename from pg_tables where schemaname = 'app' order by 1").fetchall()
        names = [sql.Identifier("app", name) for (name,) in tables] + [sql.Identifier("procrastinate_jobs")]
        count = sql.SQL("select count(*) from {}")
        counts = {name.as_string(conn): conn.execute(count.format(name)).fetchall()[0][0] for name in names}
    return counts if audit else {k: v for k, v in counts.items() if "audit_log" not in k}


async def test_preview_returns_trace_compiled_and_hash(rw_engine, client, tenant, headers):
    response = await client.post("/v1/preview/call", json=await inbound(rw_engine, tenant), headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    compiled = CompiledCall.model_validate(body["compiled"])
    assert set(body) == {"routing_trace", "compiled", "config_hash", "warnings"}
    assert body["config_hash"] == config_hash(compiled)
    assert (compiled.versions.agent_version_id, compiled.versions.agent_draft_revision) == (
        tenant.agent_version_id,
        None,
    )
    chosen = body["routing_trace"]["chosen"]
    assert (chosen["source"], chosen["rank"], chosen["language"], body["warnings"]) == (
        "tenant_default",
        5,
        "hi-IN",
        [],
    )


async def test_preview_of_a_draft_carries_the_draft_revision(rw_engine, client, tenant, headers):
    draft = agent_config(tenant, instructions="Draft desk: one question only.")
    created = await configs.create(
        rw_engine, tenant.tenant_id, "agent", slug="desk", name="Desk", config=draft, actor=SYSTEM
    )
    await configs.put_draft(rw_engine, tenant.tenant_id, "agent", created.id, if_match=1, config=draft, actor=SYSTEM)
    body = await inbound(rw_engine, tenant, agent="desk", draft=True)
    response = await client.post("/v1/preview/call", json=body, headers=headers)
    assert response.status_code == 200, response.text
    compiled = CompiledCall.model_validate(response.json()["compiled"])
    assert (compiled.versions.agent_version_id, compiled.versions.agent_draft_revision) == (None, 2)
    assert "Draft desk: one question only." in compiled.flow.role_message
    published = await client.post("/v1/preview/call", json=body | {"draft": False}, headers=headers)
    assert (published.status_code, published.json()) == (
        422,
        {"code": "validation_failed", "message": "agent desk is not published"},
    )
    missing = await client.post("/v1/preview/call", json=body | {"agent": "nobody"}, headers=headers)
    assert (missing.status_code, missing.json()["code"]) == (404, "not_found")


async def test_preview_with_a_callee_fixture_compiles_the_gate(rw_engine, jobs, client, tenant, headers):
    config = agent_config(
        tenant,
        identity={"check": "name_confirm"},
        post_identity_context="Plan {{ vars.plan }}.",
        variables=[{"key": "plan", "type": "string", "default": "basic"}],
    )
    agent = await configs.create(
        rw_engine, tenant.tenant_id, "agent", slug="gate", name="Gate", config=config, actor=SYSTEM
    )
    await configs.publish(
        rw_engine, jobs, tenant.tenant_id, "agent", agent.id, if_match=1, platform=load_platform_texts(), actor=SYSTEM
    )
    callee = {"source": "upload", "contact_id": "00000000-0000-4000-8000-000000000009", "name": "Asha Verma"}
    callee |= {"first_name": "Asha"}
    body = await inbound(rw_engine, tenant, agent="gate", callee=callee, variables={"plan": "gold"})
    response = await client.post("/v1/preview/call", json=body, headers=headers)
    assert response.status_code == 200, response.text
    compiled = CompiledCall.model_validate(response.json()["compiled"])
    assert (compiled.flow.initial_node, list(compiled.flow.nodes)) == ("verify_identity", ["verify_identity", "main"])
    assert any("Plan gold." in m.content for m in compiled.flow.nodes["main"].task_messages)
    assert "Asha" in compiled.flow.nodes["verify_identity"].task_messages[0].content
    unknown = await client.post("/v1/preview/call", json=body | {"callee": None}, headers=headers)
    assert CompiledCall.model_validate(unknown.json()["compiled"]).flow.initial_node == "main"


async def test_preview_refuses_a_bad_request(rw_engine, client, tenant, headers):
    refused = await client.post("/v1/preview/call", json={"direction": "inbound"}, headers=headers)
    assert (refused.status_code, refused.json()["code"]) == (422, "validation_failed")


async def test_preview_writes_nothing(pg, rw_engine, client, tenant, headers):
    body = await inbound(rw_engine, tenant)
    before = row_counts(pg)
    assert (await client.post("/v1/preview/call", json=body, headers=headers)).status_code == 200
    assert row_counts(pg) == before


SEGMENT_MATCH = {"found": True, "contact": {"external_id": "L1", "name": "Lookup Person"}}
SEGMENT_MATCH["contact"]["attributes"] = {"segment": "premium"}


async def premium(rw_engine, jobs, tenant: TenantIds) -> UUID:
    await gate_on(rw_engine, tenant.tenant_id)
    await declare(rw_engine, tenant.tenant_id, "segment", prompt_visible=True)
    await configure_lookup(rw_engine, tenant.tenant_id)
    agent = await configs.create(
        rw_engine, tenant.tenant_id, "agent", slug="premium", name="Premium", config=agent_config(tenant), actor=SYSTEM
    )
    await configs.publish(
        rw_engine, jobs, tenant.tenant_id, "agent", agent.id, if_match=1, platform=load_platform_texts(), actor=SYSTEM
    )
    await add_rule(rw_engine, tenant.tenant_id, premium_rule(), agent.id)
    return agent.id


async def test_preview_without_live_lookup_warns_and_writes_nothing(pg, rw_engine, jobs, client, tenant, headers):
    await premium(rw_engine, jobs, tenant)
    await upload(rw_engine, tenant.tenant_id, "+919000000002", external_id="E1", attributes={"segment": "premium"})
    body = await inbound(rw_engine, tenant)
    before = row_counts(pg, audit=False)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(PINNED_URL).respond(200, json=SEGMENT_MATCH)
        response = await client.post("/v1/preview/call", json=body, headers=headers)
    assert response.status_code == 200, response.text
    trace = response.json()["routing_trace"]
    assert route.call_count == 0
    assert "lookup_skipped_in_preview" in response.json()["warnings"]
    assert (trace["lookup"]["outcome"], trace["chosen"]["source"]) == ("not_configured", "rule")
    assert trace["inputs_preview"]["callee.source"] == "upload"
    assert row_counts(pg, audit=False) == before
    [shown] = previewed(pg)
    [contact] = await contacts(rw_engine, tenant.tenant_id)
    assert shown == {"phone": "+919000000002", "contact_ids": [str(contact.id)], "lookup": False}


async def test_preview_without_contacts_read_skips_contacts_and_the_lookup(
    pg, rw_engine, jobs, client, tenant, config_only
):
    await premium(rw_engine, jobs, tenant)
    await upload(rw_engine, tenant.tenant_id, "+919000000002", external_id="E1", attributes={"segment": "premium"})
    body = await inbound(rw_engine, tenant, live_lookup=True)
    before = row_counts(pg)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(PINNED_URL).respond(200, json=SEGMENT_MATCH)
        response = await client.post("/v1/preview/call", json=body, headers=config_only)
    assert response.status_code == 200, response.text
    found = response.json()
    assert route.call_count == 0
    assert "contacts_skipped_in_preview" in found["warnings"]
    assert (found["routing_trace"]["inputs_preview"]["callee.source"], found["routing_trace"]["chosen"]["source"]) == (
        "none",
        "tenant_default",
    )
    assert "Lookup Person" not in response.text and "E1" not in response.text
    assert row_counts(pg) == before


async def test_preview_routed_equals_persisted_decision(pg, rw_engine, jobs, client, tenant, headers):
    await premium(rw_engine, jobs, tenant)
    body = await inbound(rw_engine, tenant, live_lookup=True, at=NOW.isoformat())
    before = row_counts(pg, audit=False)
    async with httpx.AsyncClient() as http:
        with respx.mock() as mock:
            mock.post(PINNED_URL).respond(200, json=SEGMENT_MATCH)
            response = await client.post("/v1/preview/call", json=body, headers=headers)
            assert response.status_code == 200, response.text
            assert row_counts(pg, audit=False) == before
            assert previewed(pg) == [{"phone": "+919000000002", "contact_ids": [], "lookup": True}]
            inputs = CallSetupInputs(
                tenant_id=tenant.tenant_id,
                direction="inbound",
                phone_number_id=UUID(body["phone_number_id"]),
                from_e164="+919000000002",
                to_e164="+919000000001",
                call_id=new_id(),
                now=NOW,
                lookup_budget_ms=1500,
                retries=0,
            )
            persisted = await prepare_call(rw_engine, inputs, env="test", dry_run=False, lookup=lookup_client(http))
    preview = response.json()["routing_trace"]
    assert (preview["chosen"]["source"], preview["lookup"]["outcome"]) == ("rule", "matched")
    assert comparable(preview) == comparable(persisted.decision)
    assert [c.external_id for c in await contacts(rw_engine, tenant.tenant_id)] == ["L1"]


async def test_preview_derives_number_e164(rw_engine, client, tenant, headers):
    body = await inbound(rw_engine, tenant, at="2026-10-10T20:30:00+05:30")
    del body["to_e164"]
    response = await client.post("/v1/preview/call", json=body, headers=headers)
    assert response.status_code == 200, response.text
    preview = response.json()["routing_trace"]["inputs_preview"]
    assert (preview["call.number"], preview["call.local_time"]) == ("+919000000001", "20:30")
    outbound = {"direction": "outbound", "phone_number_id": body["phone_number_id"], "to_e164": "+919000000002"}
    sent = await client.post("/v1/preview/call", json=outbound, headers=headers)
    assert sent.status_code == 200, sent.text
    assert sent.json()["routing_trace"]["inputs_preview"]["call.number"] == "+919000000001"
    missing = await client.post("/v1/preview/call", json=outbound | {"phone_number_id": str(new_id())}, headers=headers)
    assert (missing.status_code, missing.json()["errors"][0]["loc"]) == (422, ["body", "phone_number_id"])
