import base64
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import UUID

import httpx
import procrastinate
import pytest
import respx
from api_harness import ApiClient, Browser, api_client, make_api_deps, sign_in, unique
from engine_harness import KEY
from factories import PLIVO_AUTH_ID, insert_carrier_account, insert_phone_number, insert_tenant
from sqlalchemy import insert, select, update
from structlog.testing import capture_logs

from kahiye.api.permissions import Role
from kahiye.core.anchoring import AWS_IP_RANGES_URL, IpRanges
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms, secret_context
from kahiye.core.models.config import Agent, AgentVersion
from kahiye.core.models.telephony import CarrierAccount, PhoneNumber
from kahiye.core.models.tenancy import AuditLog, Secret, Tenant
from kahiye.core.urls import VoiceUrlError
from kahiye.jobs import app as jobs_app

NUMBER = "+919000000021"
OTHER = "+919000000022"
PLIVO = "https://api.plivo.com"
ACCOUNT = f"{PLIVO}/v1/Account/{PLIVO_AUTH_ID}"
RANGES = {"prefixes": [{"ip_prefix": "13.232.0.0/14", "region": "ap-south-1"}], "ipv6_prefixes": []}
TOKEN = "plivo-test-token"


@dataclass
class World:
    client: ApiClient
    plivo: respx.MockRouter
    tenant_id: UUID
    carrier_id: UUID
    admin: Browser
    addresses: list[str]
    create_app: respx.Route
    link: respx.Route


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


@pytest.fixture
async def world(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[World]:
    addresses = ["13.232.0.10"]

    async def resolve(host: str) -> list[str]:
        return addresses

    with respx.mock(assert_all_called=False) as plivo:
        plivo.get(AWS_IP_RANGES_URL).respond(json=RANGES)
        create_app = plivo.post(f"{ACCOUNT}/Application/").respond(201, json={"app_id": "app-1"})
        link = plivo.post(f"{ACCOUNT}/Number/{NUMBER.lstrip('+')}/").respond(202, json={})
        http = httpx.AsyncClient()
        deps = make_api_deps(pg, rw_engine, auth_engine, jobs, http=http, ip_ranges=IpRanges(http), resolve=resolve)
        async with api_client(deps) as client:
            tid = (await insert_tenant(rw_engine, slug=unique("t"))).tenant_id
            carrier_id = await seal_carrier(rw_engine, tid)
            admin = await sign_in(
                client, auth_engine, rw_engine, email=f"{unique('admin')}@x.test", role="admin", tenant_id=tid
            )
            yield World(client, plivo, tid, carrier_id, admin, addresses, create_app, link)


async def seal_carrier(rw_engine, tenant_id: UUID) -> UUID:
    carrier_id = await insert_carrier_account(rw_engine, tenant_id)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        secret_id = await conn.scalar(select(CarrierAccount.token_secret_id).where(CarrierAccount.id == carrier_id))
        assert secret_id is not None
        ciphertext, _ = LocalKms(base64.b64decode(KEY)).encrypt(TOKEN.encode(), secret_context(tenant_id, secret_id))
        await conn.execute(update(Secret).where(Secret.id == secret_id).values(ciphertext=ciphertext))
    return carrier_id


def body(world: World, **extra) -> dict:
    return {
        "e164": NUMBER,
        "alias": "Helpline",
        "carrier_account_id": str(world.carrier_id),
        "series": "landline_10d",
        "purposes": ["service"],
    } | extra


async def register(world: World, **extra) -> httpx.Response:
    return await world.client.post("/v1/numbers", json=body(world, **extra), headers=world.admin.headers(True))


async def audit_actions(rw_engine, tenant_id: UUID) -> list[str]:
    async with tenant_tx(rw_engine, tenant_id) as conn:
        return list(await conn.scalars(select(AuditLog.action).order_by(AuditLog.created_at)))


async def stored(rw_engine, tenant_id: UUID) -> list:
    async with tenant_tx(rw_engine, tenant_id) as conn:
        return list((await conn.execute(select(PhoneNumber))).all())


async def test_register_pushes_the_application_and_audits(world, rw_engine):
    response = await register(world)
    assert response.status_code == 201, response.text
    view = response.json()
    assert (view["e164"], view["alias"], view["inbound_enabled"], view["inbound_reserve_slots"]) == (
        NUMBER,
        "Helpline",
        False,
        2,
    )
    [app_call] = world.create_app.calls
    assert app_call.request.url.path.endswith("/Application/")
    pushed = json.loads(app_call.request.content)
    assert pushed["answer_url"] == "https://voice.example.test/plivo/answer"
    assert pushed["hangup_url"] == "https://voice.example.test/plivo/hangup"
    auth = base64.b64decode(app_call.request.headers["Authorization"].removeprefix("Basic ")).decode()
    assert auth == f"{PLIVO_AUTH_ID}:{TOKEN}"
    assert json.loads(world.link.calls.last.request.content) == {"app_id": "app-1"}
    async with tenant_tx(rw_engine, world.tenant_id) as conn:
        assert await conn.scalar(select(CarrierAccount.plivo_app_id)) == "app-1"
    assert await audit_actions(rw_engine, world.tenant_id) == ["number.registered"]
    listed = await world.client.get("/v1/numbers", headers=world.admin.headers(False))
    assert [n["e164"] for n in listed.json()] == [NUMBER]
    accounts = await world.client.get("/v1/carrier-accounts", headers=world.admin.headers(False))
    assert accounts.json() == [{"id": str(world.carrier_id), "provider": "plivo", "auth_id": PLIVO_AUTH_ID}]


async def test_register_refuses_a_number_live_elsewhere(world, rw_engine):
    other = (await insert_tenant(rw_engine, slug=unique("o"))).tenant_id
    await insert_phone_number(rw_engine, other, e164=NUMBER)
    response = await register(world)
    assert (response.status_code, response.json()["code"]) == (409, "number_taken")
    assert not world.create_app.called
    assert await stored(rw_engine, world.tenant_id) == []


async def test_register_refuses_unanchored_voice_host(world, rw_engine):
    world.addresses[:] = ["3.5.0.1"]
    response = await register(world)
    assert (response.status_code, response.json()["code"]) == (422, "anchoring_refused")
    assert "voice.example.test" in response.json()["message"]
    assert not world.create_app.called
    assert await stored(rw_engine, world.tenant_id) == []


async def test_reserve_defaults_to_tenant_limit_and_is_editable(world):
    created = (await register(world)).json()
    assert created["inbound_reserve_slots"] == 2
    headers = world.admin.headers(True)
    ok = await world.client.patch(f"/v1/numbers/{created['id']}", json={"inbound_reserve_slots": 5}, headers=headers)
    assert (ok.status_code, ok.json()["inbound_reserve_slots"]) == (200, 5)
    bad = await world.client.patch(f"/v1/numbers/{created['id']}", json={"inbound_reserve_slots": 21}, headers=headers)
    assert bad.status_code == 422
    paused = await world.client.patch(f"/v1/numbers/{created['id']}", json={"paused": True}, headers=headers)
    assert paused.json()["paused_at"] is not None
    resumed = await world.client.patch(
        f"/v1/numbers/{created['id']}", json={"paused": False, "alias": "Main"}, headers=headers
    )
    assert (resumed.json()["paused_at"], resumed.json()["alias"]) == (None, "Main")


async def test_enable_inbound_needs_fallback_xml(world, rw_engine, monkeypatch):
    created = (await register(world)).json()
    url, headers = f"/v1/numbers/{created['id']}", world.admin.headers(True)
    refused = await world.client.patch(url, json={"inbound_enabled": True}, headers=headers)
    assert (refused.status_code, refused.json()["code"]) == (422, "fallback_not_published")

    async def current(conn, settings, tenant_id) -> bool:
        return True

    monkeypatch.setattr("kahiye.tenants.numbers.fallback_is_current", current)
    refused = await world.client.patch(url, json={"inbound_enabled": True}, headers=headers)
    assert (refused.status_code, refused.json()["code"]) == (422, "agent_not_inbound")
    async with tenant_tx(rw_engine, world.tenant_id) as conn:
        agent_id = await conn.scalar(select(Agent.id))
        version_id = new_id()
        await conn.execute(
            insert(AgentVersion).values(
                id=version_id,
                tenant_id=world.tenant_id,
                agent_id=agent_id,
                version_no=2,
                config={"schema_version": 1, "directions": ["inbound"]},
                config_hash="sha256:" + "1" * 64,
            )
        )
        await conn.execute(update(Agent).values(current_version_id=version_id))
    enabled = await world.client.patch(url, json={"inbound_enabled": True}, headers=headers)
    assert (enabled.status_code, enabled.json()["inbound_enabled"]) == (200, True)
    assert await audit_actions(rw_engine, world.tenant_id) == ["number.registered", "number.updated"]


async def test_carrier_failure_is_502_audited_and_a_reregister_retries(world, rw_engine):
    world.link.respond(500, text="boom: plivo internal detail")
    with capture_logs() as logs:
        response = await register(world)
    assert (response.status_code, response.json()) == (
        502,
        {"code": "carrier_error", "message": "the carrier did not accept the number; try again later"},
    )
    assert "plivo internal detail" in str([log for log in logs if log["event"] == "carrier_push_failed"])
    [row] = await stored(rw_engine, world.tenant_id)
    assert (row.e164, row.inbound_enabled) == (NUMBER, False)
    assert await audit_actions(rw_engine, world.tenant_id) == ["number.registered", "number.carrier_failed"]
    world.link.respond(202, json={})
    update_app = world.plivo.post(f"{ACCOUNT}/Application/app-1/").respond(202, json={})
    retried = await register(world)
    assert (retried.status_code, retried.json()["id"]) == (200, str(row.id))
    assert (world.link.call_count, update_app.call_count) == (2, 1)
    assert await audit_actions(rw_engine, world.tenant_id) == ["number.registered", "number.carrier_failed"]
    assert len(await stored(rw_engine, world.tenant_id)) == 1


async def test_reregister_on_another_carrier_account_is_409(world, rw_engine):
    assert (await register(world)).status_code == 201
    async with tenant_tx(rw_engine, world.tenant_id) as conn:
        account = (await conn.execute(select(CarrierAccount))).one()
        other = new_id()
        await conn.execute(
            insert(CarrierAccount).values(
                id=other,
                tenant_id=world.tenant_id,
                provider="plivo",
                auth_id="MAOTHER0000000000000",
                token_secret_id=account.token_secret_id,
                api_base=PLIVO,
                pacing_key="MAOTHER0000000000000",
            )
        )
    response = await register(world, carrier_account_id=str(other))
    assert (response.status_code, response.json()["code"]) == (409, "number_taken")


async def test_only_the_live_e164_conflict_is_number_taken(world, monkeypatch):
    async def anything(conn, agent_id) -> None:
        return None

    monkeypatch.setattr("kahiye.tenants.numbers.check_inbound_agent", anything)
    response = await register(world, inbound_default_agent_id=str(new_id()))
    assert (response.status_code, response.json()["code"]) == (500, "internal_error")


async def test_anchoring_lookup_failures_are_clean_errors(world, rw_engine, monkeypatch):
    world.plivo.get(AWS_IP_RANGES_URL).respond(503, text="aws says no")
    unavailable = await register(world)
    assert (unavailable.status_code, unavailable.json()) == (
        502,
        {"code": "anchoring_unavailable", "message": "the anchoring check could not run; try again later"},
    )
    world.plivo.get(AWS_IP_RANGES_URL).respond(200, text="not json")
    assert (await register(world)).json()["code"] == "anchoring_unavailable"

    def no_host(settings, path, *, websocket=False):
        raise VoiceUrlError("no voice host: set KAHIYE_VOICE_BASE_URL or KAHIYE_BASE_DOMAIN")

    monkeypatch.setattr("kahiye.tenants.numbers.voice_url", no_host)
    missing = await register(world)
    assert (missing.status_code, missing.json()["code"]) == (422, "voice_host_missing")
    assert "KAHIYE_" not in missing.text
    assert await stored(rw_engine, world.tenant_id) == []


async def test_tenant_default_reserve_is_clamped_to_20(world, rw_engine):
    async with tenant_tx(rw_engine, world.tenant_id) as conn:
        settings = await conn.scalar(select(Tenant.settings)) or {}
        settings["limits"] = settings.get("limits", {}) | {"inbound_reserve_slots": 50}
        await conn.execute(update(Tenant).values(settings=settings))
    response = await register(world)
    assert (response.status_code, response.json()["inbound_reserve_slots"]) == (201, 20)


async def test_reserve_bounds_on_register(world):
    assert (await register(world, inbound_reserve_slots=21)).status_code == 422
    zero = await register(world, inbound_reserve_slots=0)
    assert (zero.status_code, zero.json()["inbound_reserve_slots"]) == (201, 0)


async def test_another_tenants_carrier_account_is_422(world, rw_engine):
    other = (await insert_tenant(rw_engine, slug=unique("o"))).tenant_id
    theirs = await insert_carrier_account(rw_engine, other)
    response = await register(world, carrier_account_id=str(theirs))
    assert (response.status_code, response.json()["errors"][0]["type"]) == (422, "unknown_carrier_account")
    assert not world.create_app.called


async def test_frozen_tenant_refuses_number_writes(world, rw_engine):
    created = (await register(world)).json()
    async with tenant_tx(rw_engine, world.tenant_id) as conn:
        await conn.execute(update(Tenant).values(status="frozen"))
    headers = world.admin.headers(True)
    refused = await world.client.post("/v1/numbers", json=body(world, e164=OTHER), headers=headers)
    assert (refused.status_code, refused.json()["code"]) == (403, "tenant_frozen")
    patched = await world.client.patch(f"/v1/numbers/{created['id']}", json={"alias": "x"}, headers=headers)
    assert (patched.status_code, patched.json()["code"]) == (403, "tenant_frozen")
    assert (await world.client.get("/v1/numbers", headers=world.admin.headers(False))).status_code == 200


async def inbound_agent(rw_engine, tenant_id: UUID) -> UUID:
    agent_id, version_id = new_id(), new_id()
    config = {"schema_version": 1, "directions": ["inbound"]}
    async with tenant_tx(rw_engine, tenant_id) as conn:
        await conn.execute(
            insert(Agent).values(
                id=agent_id,
                tenant_id=tenant_id,
                slug=unique("in").replace("-", "_"),
                name="Inbound",
                draft_config=config,
                current_version_id=version_id,
            )
        )
        await conn.execute(
            insert(AgentVersion).values(
                id=version_id,
                tenant_id=tenant_id,
                agent_id=agent_id,
                version_no=1,
                config=config,
                config_hash="sha256:" + "2" * 64,
            )
        )
    return agent_id


async def test_clearing_the_agent_on_an_inbound_number_rechecks_the_default(world, rw_engine, monkeypatch):
    async def current(conn, settings, tenant_id) -> bool:
        return True

    monkeypatch.setattr("kahiye.tenants.numbers.fallback_is_current", current)
    agent_id = await inbound_agent(rw_engine, world.tenant_id)
    created = (await register(world, inbound_default_agent_id=str(agent_id))).json()
    url, headers = f"/v1/numbers/{created['id']}", world.admin.headers(True)
    assert (await world.client.patch(url, json={"inbound_enabled": True}, headers=headers)).status_code == 200
    cleared = await world.client.patch(url, json={"inbound_default_agent_id": None}, headers=headers)
    assert (cleared.status_code, cleared.json()["code"]) == (422, "agent_not_inbound")
    async with tenant_tx(rw_engine, world.tenant_id) as conn:
        assert await conn.scalar(select(PhoneNumber.inbound_default_agent_id)) == agent_id
    await world.client.patch(url, json={"inbound_enabled": False}, headers=headers)
    off = await world.client.patch(url, json={"inbound_default_agent_id": None}, headers=headers)
    assert (off.status_code, off.json()["inbound_default_agent_id"]) == (200, None)


async def test_editor_cannot_register_numbers(world, auth_engine, rw_engine):
    role: Role = "editor"
    editor = await sign_in(
        world.client, auth_engine, rw_engine, email=f"{unique(role)}@x.test", role=role, tenant_id=world.tenant_id
    )
    response = await world.client.post("/v1/numbers", json=body(world), headers=editor.headers(True))
    assert (response.status_code, response.json()["code"]) == (403, "role_insufficient")
    assert (await world.client.get("/v1/numbers", headers=editor.headers(False))).status_code == 200
    assert await stored(rw_engine, world.tenant_id) == []
