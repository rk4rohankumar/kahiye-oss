import re
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import httpx
import procrastinate
import psycopg
import pytest
from api_harness import make_api_deps
from engine_harness import CALLEE, FIXED_NOW, SeededTenant, engine_settings, seed_outbound_tenant
from sqlalchemy import text
from structlog.testing import capture_logs

from kahiye.api.app import create_app
from kahiye.api.deps import ApiDeps
from kahiye.core.kms import LocalKms
from kahiye.jobs import app as jobs_app
from kahiye.tenants.api_keys import create_api_key, revoke_api_key

KMS = LocalKms(bytes(range(32)))
REQUEST_ID = re.compile(r"^req_[0-9a-f]{20}$")


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


@pytest.fixture
async def client(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[httpx.AsyncClient]:
    deps = make_api_deps(pg, rw_engine, auth_engine, jobs, clock=lambda: FIXED_NOW)
    transport = httpx.ASGITransport(create_app(deps.settings, deps=deps))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        yield client


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    return await seed_outbound_tenant(rw_engine, KMS)


async def api_key(rw_engine, tenant: SeededTenant, scopes: tuple[str, ...] = ("calls:write",)) -> tuple[str, UUID]:
    key = await create_api_key(rw_engine, tenant.tenant_id, name="test", scopes=scopes, env="test")
    return key.token, key.key_id


async def post_call(
    client: httpx.AsyncClient, token: str | None, body: dict[str, Any] | None = None, *, key: str | None = "idem-0001"
) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if key is not None:
        headers["Idempotency-Key"] = key
    return await client.post("/v1/calls", json={"to": CALLEE} if body is None else body, headers=headers)


def call_row(pg, call_id: str) -> tuple[Any, ...]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        query = "select status, requested_by_kind, requested_by_id, idempotency_key from app.calls where id = %s"
        found = conn.execute(query, (call_id,)).fetchone()
    assert found is not None
    return found


def last_used(pg, key_id: UUID) -> Any:
    with psycopg.connect(pg.superuser_dsn) as conn:
        [(value,)] = conn.execute("select last_used_at from app.api_keys where id = %s", (key_id,)).fetchall()
    return value


async def test_post_calls_returns_202_with_the_intent(pg, rw_engine, client, tenant):
    token, key_id = await api_key(rw_engine, tenant)
    response = await post_call(client, token)
    assert response.status_code == 202
    body = response.json()
    assert (set(body), body["status"], body["not_before"]) == (
        {"id", "status", "not_before"},
        "queued",
        "2026-10-05T04:30:00Z",
    )
    assert call_row(pg, body["id"]) == ("queued", "api_key", key_id, "idem-0001")


async def test_replay_returns_200_and_reused_key_409(rw_engine, client, tenant):
    token, _ = await api_key(rw_engine, tenant)
    first = await post_call(client, token)
    replay = await post_call(client, token)
    reused = await post_call(client, token, {"to": "+919000000003"})
    assert (first.status_code, replay.status_code, replay.json()) == (202, 200, first.json())
    assert (reused.status_code, reused.json()["code"]) == (409, "idempotency_key_reused")


@pytest.mark.parametrize("kind", ["missing", "basic", "malformed", "unknown_prefix", "wrong_secret", "revoked"])
async def test_bad_credentials_are_401(pg, rw_engine, client, tenant, kind):
    token, key_id = await api_key(rw_engine, tenant)
    prefix = token.split("_")[2]
    headers = {
        "missing": {},
        "basic": {"Authorization": "Basic dXNlcjpwYXNz"},
        "malformed": {"Authorization": "Bearer not-a-key"},
        "unknown_prefix": {"Authorization": f"Bearer {token.replace(prefix, '0' * 12)}"},
        "wrong_secret": {"Authorization": f"Bearer {token[:-4]}AAAA"},
        "revoked": {"Authorization": f"Bearer {token}"},
    }[kind]
    if kind == "revoked":
        assert await revoke_api_key(rw_engine, prefix)
    response = await client.post("/v1/calls", json={"to": CALLEE}, headers=headers | {"Idempotency-Key": "idem-0001"})
    assert (response.status_code, response.json()) == (
        401,
        {"code": "unauthenticated", "message": "a valid API key is required: Authorization: Bearer <key>"},
    )
    assert last_used(pg, key_id) is None


async def test_key_without_calls_write_is_403(rw_engine, client, tenant):
    token, _ = await api_key(rw_engine, tenant, scopes=("read",))
    response = await post_call(client, token)
    assert (response.status_code, response.json()["code"]) == (403, "scope_missing")


async def test_missing_idempotency_key_is_422_with_its_loc(rw_engine, client, tenant):
    token, _ = await api_key(rw_engine, tenant)
    response = await post_call(client, token, key=None)
    assert response.status_code == 422
    body = response.json()
    assert (body["code"], [e["loc"] for e in body["errors"]]) == ("validation_failed", [["header", "Idempotency-Key"]])


async def test_validation_errors_use_the_shared_shape(rw_engine, client, tenant):
    token, _ = await api_key(rw_engine, tenant)
    cases = [
        ({"to": "9000000002"}, ["body", "to"], "string_pattern_mismatch"),
        ({"to": CALLEE, "callback_url": "https://x.test"}, ["body", "callback_url"], "extra_forbidden"),
        ({"to": CALLEE, "variables": {"_x": 1}}, ["body", "variables"], "value_error"),
    ]
    for body, loc, kind in cases:
        response = await post_call(client, token, body)
        assert response.status_code == 422
        payload = response.json()
        assert (set(payload), payload["code"], payload["message"]) == (
            {"code", "message", "errors"},
            "validation_failed",
            "the request is invalid",
        )
        [error] = payload["errors"]
        assert (error["loc"], error["type"], set(error)) == (loc, kind, {"loc", "msg", "type"})


async def test_intent_errors_map_to_their_codes(pg, rw_engine, client, tenant):
    token, _ = await api_key(rw_engine, tenant)
    unknown_agent = await post_call(client, token, {"to": CALLEE, "agent": "nobody"}, key="idem-0001")
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute("update app.phone_numbers set paused_at = now()")
    no_number = await post_call(client, token, key="idem-0003")
    assert [(r.status_code, r.json()["code"]) for r in (unknown_agent, no_number)] == [
        (404, "agent_not_found"),
        (422, "from_number_required"),
    ]


async def test_post_calls_refuses_faults_with_422_in_prod(pg, rw_engine, auth_engine, jobs, tenant):
    token, _ = await api_key(rw_engine, tenant)
    prod_settings = engine_settings(pg, env="prod", provider_mode="live", dev_kms_key=None)
    deps = make_api_deps(pg, rw_engine, auth_engine, jobs, settings=prod_settings, clock=lambda: FIXED_NOW)
    transport = httpx.ASGITransport(create_app(deps.settings, deps=deps))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as prod:
        response = await post_call(prod, token, {"to": CALLEE, "variables": {"_faults": {"lookup_hang": True}}})
    assert (response.status_code, response.json()["code"]) == (422, "faults_not_allowed")
    with psycopg.connect(pg.superuser_dsn) as conn:
        assert conn.execute("select count(*) from app.calls").fetchone() == (0,)


async def test_malformed_faults_is_validation_failed_with_its_loc(rw_engine, client, tenant):
    token, _ = await api_key(rw_engine, tenant)
    response = await post_call(client, token, {"to": CALLEE, "variables": {"_faults": {"stt_fail_after_s": -1}}})
    assert response.status_code == 422
    payload = response.json()
    [error] = payload["errors"]
    assert (payload["code"], error["loc"], error["type"]) == (
        "validation_failed",
        ["body", "variables", "_faults", "stt_fail_after_s"],
        "greater_than",
    )


async def test_every_response_carries_a_request_id(rw_engine, client, tenant):
    token, _ = await api_key(rw_engine, tenant)
    read_only, _ = await api_key(rw_engine, tenant, scopes=("read",))
    responses = [
        await post_call(client, token),
        await post_call(client, token),
        await post_call(client, None),
        await post_call(client, read_only),
        await post_call(client, token, {"to": CALLEE, "agent": "nobody"}, key="idem-0002"),
        await post_call(client, token, {"to": "+919000000003"}),
        await post_call(client, token, key=None),
        await client.get("/v1/unknown"),
        await client.get("/live"),
    ]
    assert [r.status_code for r in responses] == [202, 200, 401, 403, 404, 409, 422, 404, 200]
    ids = [r.headers["X-Kahiye-Request-Id"] for r in responses]
    assert all(REQUEST_ID.match(value) for value in ids) and len(set(ids)) == len(ids)
    assert responses[7].json() == {"code": "not_found", "message": "Not Found"}


async def test_frozen_tenant_is_403(pg, rw_engine, client, tenant):
    token, _ = await api_key(rw_engine, tenant)
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute("update app.tenants set status = 'frozen'")
    response = await post_call(client, token)
    assert (response.status_code, response.json()["code"]) == (403, "tenant_frozen")


async def test_unhandled_error_is_a_500_in_the_shared_shape(monkeypatch, rw_engine, client, tenant):
    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("connection lost")

    monkeypatch.setattr("kahiye.api.calls.create_call_intent", broken)
    token, _ = await api_key(rw_engine, tenant)
    with capture_logs() as logs:
        response = await post_call(client, token)
    assert (response.status_code, REQUEST_ID.match(response.headers["X-Kahiye-Request-Id"]) is not None) == (500, True)
    assert response.json() == {"code": "internal_error", "message": "the request could not be completed"}
    [logged] = [log for log in logs if log["event"] == "api_unhandled_error"]
    assert (logged["method"], logged["path"], token in str(logged)) == ("POST", "/v1/calls", False)
    assert logged["request_id"] == response.headers["X-Kahiye-Request-Id"]


async def test_last_used_at_is_tracked(pg, rw_engine, client, tenant):
    token, key_id = await api_key(rw_engine, tenant)
    assert last_used(pg, key_id) is None
    await post_call(client, token)
    assert last_used(pg, key_id) is not None


async def test_lifespan_opens_and_closes_the_api_deps(pg):
    app = create_app(engine_settings(pg, auth_database_url=pg.app_auth_dsn))
    async with app.router.lifespan_context(app):
        deps = app.state.deps
        assert isinstance(deps, ApiDeps)
        async with deps.db.connect() as conn:
            assert await conn.scalar(text("select current_user")) == "app_rw"
        async with deps.auth_db.connect() as conn:
            assert await conn.scalar(text("select current_user")) == "app_auth"
        assert deps.auth_db.pool.size() == 2  # type: ignore[attr-defined]
        assert deps.jobs.connector is not jobs_app.connector
    assert "Current Checked out connections: 0" in deps.db.pool.status()
    assert deps.http.is_closed
