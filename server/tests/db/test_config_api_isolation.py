import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import procrastinate
import pytest
from api_harness import make_api_deps
from factories import insert_phone_number

from kahiye.api.app import create_app
from kahiye.contracts import TurnProfileRef
from kahiye.core.ids import new_id
from kahiye.jobs import app as jobs_app
from kahiye.tenants.api_keys import create_api_key
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import starter_agent, starter_persona

NOW = datetime(2026, 10, 10, 10, 0, tzinfo=UTC)
NOT_FOUND = "not_found"


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


@pytest.fixture
async def client(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[httpx.AsyncClient]:
    deps = make_api_deps(pg, rw_engine, auth_engine, jobs, clock=lambda: NOW)
    transport = httpx.ASGITransport(create_app(deps.settings, deps=deps))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        yield client


async def make_tenant(rw_engine, slug: str) -> TenantIds:
    return await create_tenant(
        rw_engine,
        slug=slug,
        legal_name=f"{slug} Pvt Ltd",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(brand={"hi-IN": slug}),
    )


async def bearer(rw_engine, tenant: TenantIds) -> dict[str, str]:
    key = await create_api_key(rw_engine, tenant.tenant_id, name="test", scopes=("config:write",), env="test")
    return {"Authorization": f"Bearer {key.token}"}


def agent_config(persona_id: str) -> dict[str, Any]:
    agent = starter_agent(
        persona_id=new_id(), locale="hi-IN", turn_profile=TurnProfileRef(name="pstn_c", version=1)
    ).model_dump(mode="json")
    return agent | {"default_persona_id": persona_id, "directions": ["inbound"]}


class World:
    def __init__(self, a: TenantIds, b: TenantIds, ha: dict[str, str], hb: dict[str, str]) -> None:
        self.a, self.b, self.ha, self.hb = a, b, ha, hb
        self.persona_id = ""
        self.agent_id = ""
        self.version_id = ""
        self.b_agent_id = ""
        self.phone_number_id = ""


@pytest.fixture
async def world(rw_engine, client) -> World:
    a, b = await make_tenant(rw_engine, "acme"), await make_tenant(rw_engine, "globex")
    w = World(a, b, await bearer(rw_engine, a), await bearer(rw_engine, b))
    persona = starter_persona("hi-IN").model_copy(update={"display_name": "Asha"})
    body = {"slug": "asha", "name": "Asha", "config": persona.model_dump(mode="json")}
    created = await client.post("/v1/personas", json=body, headers=w.ha)
    assert created.status_code == 201, created.text
    w.persona_id = created.json()["id"]
    assert (
        await client.post(f"/v1/personas/{w.persona_id}/publish", headers=w.ha | {"If-Match": "1"})
    ).status_code == 201
    agent = {"slug": "billing", "name": "Billing", "config": agent_config(w.persona_id)}
    created = await client.post("/v1/agents", json=agent, headers=w.ha)
    assert created.status_code == 201, created.text
    w.agent_id = created.json()["id"]
    published = await client.post(f"/v1/agents/{w.agent_id}/publish", headers=w.ha | {"If-Match": "1"})
    assert published.status_code == 201, published.text
    w.version_id = published.json()["version_id"]
    b_agent = {"slug": "support", "name": "Support", "config": agent_config(str(b.persona_id))}
    created = await client.post("/v1/agents", json=b_agent, headers=w.hb)
    assert created.status_code == 201, created.text
    w.b_agent_id = created.json()["id"]
    w.phone_number_id = str(await insert_phone_number(rw_engine, a.tenant_id, e164="+919000000001"))
    return w


@pytest.mark.parametrize("kind", ["personas", "agents"])
async def test_get_and_versions_of_another_tenants_config_are_404(client, world, kind):
    config_id = world.persona_id if kind == "personas" else world.agent_id
    own = await client.get(f"/v1/{kind}/{config_id}", headers=world.ha)
    assert own.status_code == 200
    for url in (f"/v1/{kind}/{config_id}", f"/v1/{kind}/{config_id}/versions"):
        other = await client.get(url, headers=world.hb)
        assert (other.status_code, other.json()["code"]) == (404, NOT_FOUND), url
        assert "billing" not in other.text and "Asha" not in other.text


async def test_put_draft_of_another_tenants_agent_is_404_and_changes_nothing(client, world):
    config = agent_config(world.persona_id) | {"instructions": "hijacked"}
    put = await client.put(
        f"/v1/agents/{world.agent_id}/draft", json={"config": config}, headers=world.hb | {"If-Match": "1"}
    )
    assert (put.status_code, put.json()["code"]) == (404, NOT_FOUND)
    mine = (await client.get(f"/v1/agents/{world.agent_id}", headers=world.ha)).json()
    assert (mine["revision"], mine["draft_config"]["instructions"] != "hijacked") == (1, True)


async def test_publish_of_another_tenants_agent_is_404_and_publishes_nothing(client, world):
    publish = await client.post(f"/v1/agents/{world.agent_id}/publish", headers=world.hb | {"If-Match": "1"})
    assert (publish.status_code, publish.json()["code"]) == (404, NOT_FOUND)
    versions = (await client.get(f"/v1/agents/{world.agent_id}/versions", headers=world.ha)).json()
    assert [v["id"] for v in versions] == [world.version_id]


async def test_rollback_of_another_tenants_agent_is_404(client, world):
    rollback = await client.post(
        f"/v1/agents/{world.agent_id}/rollback", json={"version_id": world.version_id}, headers=world.hb
    )
    assert (rollback.status_code, rollback.json()["code"]) == (404, NOT_FOUND)


async def test_rollback_own_agent_to_another_tenants_version_is_404(client, world):
    rollback = await client.post(
        f"/v1/agents/{world.b_agent_id}/rollback", json={"version_id": world.version_id}, headers=world.hb
    )
    assert (rollback.status_code, rollback.json()["code"]) == (404, NOT_FOUND)
    mine = (await client.get(f"/v1/agents/{world.b_agent_id}", headers=world.hb)).json()
    assert mine["current_version_id"] is None


@pytest.mark.parametrize("kind", ["personas", "agents"])
async def test_list_returns_only_the_callers_items(client, world, kind):
    slugs_a = [row["slug"] for row in (await client.get(f"/v1/{kind}", headers=world.ha)).json()]
    slugs_b = [row["slug"] for row in (await client.get(f"/v1/{kind}", headers=world.hb)).json()]
    owned_by_a = {"asha"} if kind == "personas" else {"billing"}
    assert owned_by_a <= set(slugs_a)
    assert not owned_by_a & set(slugs_b)
    assert slugs_b == (["starter"] if kind == "personas" else ["starter", "support"])


async def test_preview_draft_of_another_tenants_agent_is_404(client, world):
    body = {"direction": "inbound", "agent": "billing", "draft": True}
    response = await client.post("/v1/preview/call", json=body, headers=world.hb)
    assert (response.status_code, response.json()["code"]) == (404, NOT_FOUND)


async def test_preview_published_of_another_tenants_agent_looks_like_an_unknown_agent(client, world):
    def body(agent: str) -> dict[str, Any]:
        return {
            "direction": "inbound",
            "agent": agent,
            "phone_number_id": world.phone_number_id,
            "from_e164": "+919000000002",
            "to_e164": "+919000000001",
        }

    owner = await client.post("/v1/preview/call", json=body("billing"), headers=world.ha)
    assert owner.status_code == 200, owner.text
    other = await client.post("/v1/preview/call", json=body("billing"), headers=world.hb)
    unknown = await client.post("/v1/preview/call", json=body("nobody"), headers=world.hb)
    assert (other.status_code, other.json()["code"]) == (unknown.status_code, unknown.json()["code"])
    assert other.status_code == 422
    assert other.json()["message"].replace("billing", "nobody") == unknown.json()["message"]


async def test_preview_naming_another_tenants_phone_number_compiles_only_the_callers_data(client, world):
    body = {
        "direction": "inbound",
        "phone_number_id": world.phone_number_id,
        "from_e164": "+919000000002",
        "to_e164": "+919000000001",
    }
    mine = await client.post("/v1/preview/call", json=body, headers=world.ha)
    assert mine.status_code == 200, mine.text
    other = await client.post("/v1/preview/call", json=body, headers=world.hb)
    assert other.status_code == 200, other.text
    compiled = other.json()["compiled"]
    assert compiled["call"]["tenant_id"] == str(world.b.tenant_id)
    assert compiled["versions"]["agent_version_id"] == str(world.b.agent_version_id)
    assert compiled["versions"]["agent_version_id"] != mine.json()["compiled"]["versions"]["agent_version_id"]
    assert re.search(r"acme|billing", other.text) is None
