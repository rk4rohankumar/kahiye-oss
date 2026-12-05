import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import procrastinate
import pytest
from api_harness import make_api_deps

from kahiye.api.app import create_app
from kahiye.contracts import TurnProfileRef
from kahiye.core.ids import new_id
from kahiye.jobs import app as jobs_app
from kahiye.tenants.api_keys import create_api_key
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import starter_agent, starter_persona

NOW = datetime(2026, 10, 10, 10, 0, tzinfo=UTC)
REQUEST_ID = re.compile(r"^req_[0-9a-f]{20}$")
HASH = re.compile(r"^sha256:[0-9a-f]{64}$")
ID = "00000000-0000-4000-8000-000000000001"
ROUTES = [
    ("POST", "/v1/{kind}"),
    ("GET", "/v1/{kind}"),
    ("GET", f"/v1/{{kind}}/{ID}"),
    ("PUT", f"/v1/{{kind}}/{ID}/draft"),
    ("POST", f"/v1/{{kind}}/{ID}/publish"),
    ("GET", f"/v1/{{kind}}/{ID}/versions"),
    ("POST", f"/v1/{{kind}}/{ID}/rollback"),
]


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


async def bearer(rw_engine, tenant: TenantIds, *scopes: str) -> dict[str, str]:
    key = await create_api_key(rw_engine, tenant.tenant_id, name="test", scopes=scopes or ("config:write",), env="test")
    return {"Authorization": f"Bearer {key.token}"}


def persona_body(slug: str = "asha") -> dict[str, Any]:
    persona = starter_persona("hi-IN").model_copy(update={"display_name": "Asha"})
    return {"slug": slug, "name": "Asha", "config": persona.model_dump(mode="json")}


def agent_config(persona_id: str, **fields: Any) -> dict[str, Any]:
    agent = starter_agent(
        persona_id=new_id(), locale="hi-IN", turn_profile=TurnProfileRef(name="pstn_c", version=1)
    ).model_dump(mode="json")
    return agent | {"default_persona_id": persona_id, "directions": ["inbound"]} | fields


async def published_persona(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    created = await client.post("/v1/personas", json=persona_body(), headers=headers)
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    published = await client.post(f"/v1/personas/{persona_id}/publish", headers=headers | {"If-Match": "1"})
    assert published.status_code == 201, published.text
    return persona_id


@pytest.mark.parametrize("kind", ["personas", "agents"])
@pytest.mark.parametrize(("method", "path"), ROUTES)
async def test_config_routes_need_their_permission(rw_engine, client, tenant, kind, method, path):
    url = path.format(kind=kind)
    anonymous = await client.request(method, url, json={})
    assert (anonymous.status_code, anonymous.json()["code"]) == (401, "unauthenticated")
    assert REQUEST_ID.match(anonymous.headers["X-Kahiye-Request-Id"])
    needed = "config:write or read" if method == "GET" else "config:write"
    caller = await client.request(method, url, json={}, headers=await bearer(rw_engine, tenant, "calls:write"))
    assert (caller.status_code, caller.json()) == (
        403,
        {"code": "scope_missing", "message": f"this API key lacks the {needed} scope"},
    )
    reader = await client.request(method, url, json={}, headers=await bearer(rw_engine, tenant, "read"))
    assert (reader.status_code == 403) == (method != "GET")


async def test_preview_needs_config_write(rw_engine, client, tenant):
    body = {"direction": "inbound"}
    assert (await client.post("/v1/preview/call", json=body)).status_code == 401
    reader = await client.post("/v1/preview/call", json=body, headers=await bearer(rw_engine, tenant, "calls:write"))
    assert reader.json()["code"] == "scope_missing"


async def test_create_then_put_then_publish_over_http(rw_engine, client, tenant):
    headers = await bearer(rw_engine, tenant)
    persona_id = await published_persona(client, headers)
    created = await client.post(
        "/v1/agents", json={"slug": "billing", "name": "Billing", "config": agent_config(persona_id)}, headers=headers
    )
    assert created.status_code == 201, created.text
    agent = created.json()
    assert (agent["slug"], agent["revision"], agent["current_version_id"], agent["current_version_no"]) == (
        "billing",
        1,
        None,
        None,
    )
    config = agent_config(persona_id, instructions="Help with two billing questions.")
    put = await client.put(
        f"/v1/agents/{agent['id']}/draft", json={"config": config}, headers=headers | {"If-Match": "1"}
    )
    assert (put.status_code, put.json()["revision"]) == (200, 2)
    published = await client.post(f"/v1/agents/{agent['id']}/publish", headers=headers | {"If-Match": '"2"'})
    assert published.status_code == 201, published.text
    result = published.json()
    assert (set(result), result["version_no"], result["warnings"]) == (
        {"version_id", "version_no", "config_hash", "warnings"},
        1,
        [],
    )
    assert HASH.match(result["config_hash"])
    got = (await client.get(f"/v1/agents/{agent['id']}", headers=headers)).json()
    assert (got["current_version_id"], got["current_version_no"], got["draft_config"]["instructions"]) == (
        result["version_id"],
        1,
        "Help with two billing questions.",
    )
    listed = (await client.get("/v1/agents", headers=headers)).json()
    assert [row["slug"] for row in listed] == ["billing", "starter"]
    versions = (await client.get(f"/v1/agents/{agent['id']}/versions", headers=headers)).json()
    assert [(v["id"], v["version_no"], v["config_hash"]) for v in versions] == [
        (result["version_id"], 1, result["config_hash"])
    ]


async def test_put_without_if_match_is_428(rw_engine, client, tenant):
    headers = await bearer(rw_engine, tenant)
    created = (await client.post("/v1/personas", json=persona_body(), headers=headers)).json()
    put = await client.put(
        f"/v1/personas/{created['id']}/draft", json={"config": created["draft_config"]}, headers=headers
    )
    assert (put.status_code, put.json()) == (
        428,
        {"code": "if_match_required", "message": "this request needs If-Match: <revision>"},
    )
    publish = await client.post(f"/v1/personas/{created['id']}/publish", headers=headers)
    assert publish.status_code == 428


async def test_stale_if_match_is_412(rw_engine, client, tenant):
    headers = await bearer(rw_engine, tenant)
    created = (await client.post("/v1/personas", json=persona_body(), headers=headers)).json()
    url = f"/v1/personas/{created['id']}"
    body = {"config": created["draft_config"]}
    assert (await client.put(f"{url}/draft", json=body, headers=headers | {"If-Match": "1"})).status_code == 200
    stale = await client.put(f"{url}/draft", json=body, headers=headers | {"If-Match": "1"})
    assert (stale.status_code, stale.json()) == (
        412,
        {"code": "revision_mismatch", "message": "the draft is at revision 2"},
    )
    publish = await client.post(f"{url}/publish", headers=headers | {"If-Match": "1"})
    assert (publish.status_code, publish.json()["code"]) == (412, "revision_mismatch")
    missing = await client.put(f"/v1/personas/{ID}/draft", json=body, headers=headers | {"If-Match": "1"})
    assert (missing.status_code, missing.json()["code"]) == (404, "not_found")


async def test_slug_taken_is_409(rw_engine, client, tenant):
    headers = await bearer(rw_engine, tenant)
    taken = await client.post("/v1/personas", json=persona_body("starter"), headers=headers)
    assert (taken.status_code, taken.json()) == (409, {"code": "slug_taken", "message": "slug starter is taken"})


async def test_invalid_config_is_422_validation_failed(rw_engine, client, tenant):
    headers = await bearer(rw_engine, tenant)
    body = persona_body() | {"config": persona_body()["config"] | {"languages": []}}
    refused = await client.post("/v1/personas", json=body, headers=headers)
    assert (refused.status_code, refused.json()["code"]) == (422, "validation_failed")
    assert refused.json()["errors"][0]["loc"][:3] == ["body", "config", "languages"]


async def test_publish_rejected_is_422_with_located_errors(rw_engine, client, tenant):
    headers = await bearer(rw_engine, tenant)
    persona_id = await published_persona(client, headers)
    config = agent_config(persona_id, instructions="Greet {{ contact.name }}.")
    created = (
        await client.post("/v1/agents", json={"slug": "leaky", "name": "Leaky", "config": config}, headers=headers)
    ).json()
    refused = await client.post(f"/v1/agents/{created['id']}/publish", headers=headers | {"If-Match": "1"})
    assert refused.status_code == 422
    assert refused.json() == {
        "code": "publish_rejected",
        "message": "the draft cannot be published",
        "errors": [
            {
                "loc": ["instructions"],
                "msg": "contact.name is not available before the caller's identity is confirmed",
                "type": "scope_violation",
            }
        ],
    }


async def test_rollback_over_http(rw_engine, client, tenant):
    headers = await bearer(rw_engine, tenant)
    persona_id = await published_persona(client, headers)
    url = f"/v1/personas/{persona_id}"
    renamed = persona_body()["config"] | {"display_name": "Bela"}
    await client.put(f"{url}/draft", json={"config": renamed}, headers=headers | {"If-Match": "1"})
    second = (await client.post(f"{url}/publish", headers=headers | {"If-Match": "2"})).json()
    first = (await client.get(f"{url}/versions", headers=headers)).json()[0]
    back = await client.post(f"{url}/rollback", json={"version_id": first["id"]}, headers=headers)
    assert (back.status_code, back.json()["current_version_id"], back.json()["current_version_no"]) == (
        200,
        first["id"],
        1,
    )
    assert second["version_no"] == 2
    unknown = await client.post(f"{url}/rollback", json={"version_id": ID}, headers=headers)
    assert (unknown.status_code, unknown.json()["code"]) == (404, "not_found")
