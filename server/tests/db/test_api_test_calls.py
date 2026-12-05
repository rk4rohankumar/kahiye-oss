from collections.abc import AsyncIterator
from uuid import uuid4

import procrastinate
import psycopg
import pytest
from api_harness import ApiClient, api_client, make_api_deps, sign_in, unique
from factories import heartbeat

from kahiye.jobs import app as jobs_app
from kahiye.tenants.api_keys import create_api_key
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantLimits, TenantSettings


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


@pytest.fixture
async def client(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[ApiClient]:
    async with api_client(make_api_deps(pg, rw_engine, auth_engine, jobs)) as client:
        yield client


async def demo(rw_engine, *, limits: TenantLimits | None = None) -> TenantIds:
    return await create_tenant(
        rw_engine,
        slug=unique("t"),
        legal_name="Demo",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(limits=limits or TenantLimits()),
    )


async def member(client, auth_engine, rw_engine, ids: TenantIds, role):
    return await sign_in(
        client, auth_engine, rw_engine, email=f"{unique('u')}@x.test", role=role, tenant_id=ids.tenant_id
    )


def rows(pg, query: str, *args):
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


async def test_editor_session_starts_a_test_call(client, auth_engine, rw_engine, pg):
    ids = await demo(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    editor = await member(client, auth_engine, rw_engine, ids, "editor")
    response = await client.post(
        "/api/v1/test-calls", json={"agent_id": str(ids.agent_id)}, headers=editor.headers(True)
    )
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"call_id", "offer_url", "expires_at"}
    assert body["offer_url"].startswith("http://127.0.0.1:8101/webrtc/local/offer?token=")
    assert rows(pg, "select requested_by_kind, requested_by_id from app.calls where id = %s", body["call_id"]) == [
        ("user", editor.user_id)
    ]


async def test_session_without_csrf_is_refused(client, auth_engine, rw_engine):
    ids = await demo(rw_engine)
    editor = await member(client, auth_engine, rw_engine, ids, "editor")
    response = await client.post(
        "/api/v1/test-calls", json={"agent_id": str(ids.agent_id)}, headers=editor.headers(False)
    )
    assert (response.status_code, response.json()["code"]) == (403, "csrf_failed")


async def test_viewer_is_role_insufficient(client, auth_engine, rw_engine):
    ids = await demo(rw_engine)
    viewer = await member(client, auth_engine, rw_engine, ids, "viewer")
    response = await client.post("/v1/test-calls", json={"agent_id": str(ids.agent_id)}, headers=viewer.headers(True))
    assert (response.status_code, response.json()["code"]) == (403, "role_insufficient")


async def test_builder_test_key_starts_a_test_call(client, rw_engine, pg):
    ids = await demo(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    key = await create_api_key(rw_engine, ids.tenant_id, name="k", scopes=("builder:test",), env="test")
    response = await client.post(
        "/v1/test-calls", json={"agent_id": str(ids.agent_id)}, headers={"Authorization": f"Bearer {key.token}"}
    )
    assert response.status_code == 201
    assert rows(
        pg, "select requested_by_kind, requested_by_id from app.calls where id = %s", response.json()["call_id"]
    ) == [("api_key", key.key_id)]


async def test_builder_test_key_cannot_read_or_write_config(client, rw_engine):
    ids = await demo(rw_engine)
    key = await create_api_key(rw_engine, ids.tenant_id, name="k", scopes=("builder:test",), env="test")
    response = await client.get("/v1/agents", headers={"Authorization": f"Bearer {key.token}"})
    assert (response.status_code, response.json()["code"]) == (403, "scope_missing")


async def test_config_write_key_cannot_test_call(client, rw_engine):
    ids = await demo(rw_engine)
    key = await create_api_key(rw_engine, ids.tenant_id, name="k", scopes=("config:write", "read"), env="test")
    response = await client.post(
        "/v1/test-calls", json={"agent_id": str(ids.agent_id)}, headers={"Authorization": f"Bearer {key.token}"}
    )
    assert (response.status_code, response.json()["code"]) == (403, "scope_missing")
    assert "builder:test" in response.json()["message"]


@pytest.mark.parametrize("status", ["frozen", "suspended"])
async def test_frozen_or_suspended_tenant_is_refused(client, auth_engine, rw_engine, pg, status):
    ids = await demo(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    editor = await member(client, auth_engine, rw_engine, ids, "editor")
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute("update app.tenants set status = %s where id = %s", (status, ids.tenant_id))
    response = await client.post("/v1/test-calls", json={"agent_id": str(ids.agent_id)}, headers=editor.headers(True))
    assert (response.status_code, response.json()["code"]) == (403, f"tenant_{status}")
    assert rows(pg, "select id from app.calls where tenant_id = %s", ids.tenant_id) == []


async def test_capacity_is_503_with_retry_after(client, auth_engine, rw_engine):
    ids = await demo(rw_engine)
    editor = await member(client, auth_engine, rw_engine, ids, "editor")
    response = await client.post("/v1/test-calls", json={"agent_id": str(ids.agent_id)}, headers=editor.headers(True))
    assert (response.status_code, response.json()["code"]) == (503, "capacity")
    assert response.headers["Retry-After"] == "5"


async def test_reserved_variable_is_422_with_loc(client, auth_engine, rw_engine):
    ids = await demo(rw_engine)
    editor = await member(client, auth_engine, rw_engine, ids, "editor")
    response = await client.post(
        "/v1/test-calls",
        json={"agent_id": str(ids.agent_id), "variables": {"_x": 1}},
        headers=editor.headers(True),
    )
    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["body", "variables", "_x"]


async def test_foreign_and_missing_agents_are_indistinguishable(client, auth_engine, rw_engine):
    mine, other = await demo(rw_engine), await demo(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    editor = await member(client, auth_engine, rw_engine, mine, "editor")
    foreign = await client.post("/v1/test-calls", json={"agent_id": str(other.agent_id)}, headers=editor.headers(True))
    missing = await client.post("/v1/test-calls", json={"agent_id": str(uuid4())}, headers=editor.headers(True))
    assert (foreign.status_code, foreign.json()) == (404, missing.json())
    assert missing.json()["code"] == "agent_not_found"
    foreign_persona = await client.post(
        "/v1/test-calls",
        json={"agent_id": str(mine.agent_id), "persona_id": str(other.persona_id)},
        headers=editor.headers(True),
    )
    missing_persona = await client.post(
        "/v1/test-calls",
        json={"agent_id": str(mine.agent_id), "persona_id": str(uuid4())},
        headers=editor.headers(True),
    )
    assert (foreign_persona.status_code, foreign_persona.json()) == (404, missing_persona.json())


async def test_route_is_in_openapi_once(client):
    paths = (await client.get("/openapi.json")).json()["paths"]
    assert "/v1/test-calls" in paths
    assert "/api/v1/test-calls" not in paths


async def test_a_second_running_test_call_is_429(client, auth_engine, rw_engine, pg):
    ids = await demo(rw_engine)
    await heartbeat(rw_engine, "local", cap=4)
    editor = await member(client, auth_engine, rw_engine, ids, "editor")
    body = {"agent_id": str(ids.agent_id)}
    first = await client.post("/v1/test-calls", json=body, headers=editor.headers(True))
    unclaimed = await client.post("/v1/test-calls", json=body, headers=editor.headers(True))
    assert (first.status_code, unclaimed.status_code) == (201, 201)
    assert rows(pg, "select status, ended_reason from app.calls where id = %s", first.json()["call_id"]) == [
        ("ended", "other")
    ]
    jobs = "select args->>'call_id' from procrastinate_jobs where task_name = 'postcall'"
    assert (first.json()["call_id"],) in rows(pg, jobs)
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute(
            "update app.calls set status = 'in_progress', media_started_at = now() where id = %s",
            (unclaimed.json()["call_id"],),
        )
    again = await client.post("/v1/test-calls", json=body, headers=editor.headers(True))
    assert (again.status_code, again.json()["code"]) == (429, "test_call_limit")
    assert again.json()["message"] == "you already have a test call running; end it first"


async def test_21st_test_call_start_in_an_hour_is_rate_limited(client, auth_engine, rw_engine):
    ids = await demo(rw_engine)
    editor = await member(client, auth_engine, rw_engine, ids, "editor")
    body = {"agent_id": str(ids.agent_id)}
    for _ in range(20):
        refused = await client.post("/v1/test-calls", json=body, headers=editor.headers(True))
        assert refused.json()["code"] == "capacity"
    over = await client.post("/v1/test-calls", json=body, headers=editor.headers(True))
    assert (over.status_code, over.json()["code"]) == (429, "rate_limited")
    assert int(over.headers["Retry-After"]) > 0
    other = await member(client, auth_engine, rw_engine, ids, "editor")
    assert (await client.post("/v1/test-calls", json=body, headers=other.headers(True))).json()["code"] == "capacity"
    key = await create_api_key(rw_engine, ids.tenant_id, name="k", scopes=("builder:test",), env="test")
    bearer = {"Authorization": f"Bearer {key.token}"}
    assert (await client.post("/v1/test-calls", json=body, headers=bearer)).json()["code"] == "capacity"
