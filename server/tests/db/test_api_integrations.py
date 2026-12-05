import asyncio
import base64
import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from uuid import UUID

import httpx
import lookup_server
import procrastinate
import pytest
import respx
from api_harness import ApiClient, api_client, make_api_deps, sign_in, unique
from engine_harness import KEY
from factories import insert_tenant
from sqlalchemy import delete, select, text, update
from structlog.testing import capture_logs
from typer.testing import CliRunner

from kahiye.api.permissions import Role
from kahiye.callee.conformance import CaseResult, ConformanceReport
from kahiye.cli import app as cli_app
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.integrations import Integration
from kahiye.core.models.tenancy import AuditLog, Secret, Tenant
from kahiye.core.safe_http import SafeHttp
from kahiye.jobs import app as jobs_app
from kahiye.tenants.integrations import TEST_LOCK_KEY, load_lookup_target, load_lookup_test, mark_conformance

LOOKUP_URL = "https://crm.example.test/lookup"
OTHER_URL = "https://crm2.example.test/lookup"
SAME_ORIGIN_URL = "https://crm.example.test/v2/lookup"
PINNED = "203.0.113.10"
TOKEN = "tok_lookup_auth_value_1"
NEW_TOKEN = "tok_lookup_auth_value_2"
BEARER = {"type": "bearer", "token": TOKEN}
CASES = 8
GATE_MESSAGE = (
    "Contacts and lookups are off for this workspace until its data agreement is signed. "
    "A platform admin turns them on."
)


async def safe_dns(host: str, port: int) -> list[str]:
    return ["10.0.0.5"] if host.startswith("private.") else [PINNED]


@dataclass
class World:
    client: ApiClient
    tenant_id: UUID
    slug: str
    rw_engine: object
    auth_engine: object

    async def session(self, role: Role) -> dict[str, str]:
        who = await sign_in(
            self.client,
            self.auth_engine,  # type: ignore[arg-type]
            self.rw_engine,  # type: ignore[arg-type]
            email=f"{unique(role)}@x.test",
            role=role,
            tenant_id=self.tenant_id,
        )
        return who.headers(True)


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


async def set_gate(rw_engine, tenant_id: UUID, enabled: bool) -> None:
    async with tenant_tx(rw_engine, tenant_id) as conn:
        settings = await conn.scalar(select(Tenant.settings)) or {}
        await conn.execute(update(Tenant).values(settings=settings | {"personal_data_enabled": enabled}))


async def make_world(pg, rw_engine, auth_engine, jobs, *, gate: bool) -> AsyncIterator[World]:
    async with api_client(make_api_deps(pg, rw_engine, auth_engine, jobs, safe_resolve=safe_dns)) as client:
        slug = unique("t")
        rows = await insert_tenant(rw_engine, slug=slug)
        await set_gate(rw_engine, rows.tenant_id, gate)
        yield World(client, rows.tenant_id, slug, rw_engine, auth_engine)


@pytest.fixture
async def world(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[World]:
    async for made in make_world(pg, rw_engine, auth_engine, jobs, gate=True):
        yield made


@pytest.fixture
async def gated(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[World]:
    async for made in make_world(pg, rw_engine, auth_engine, jobs, gate=False):
        yield made


@pytest.fixture
def example(monkeypatch) -> Iterator[list[httpx.Request]]:
    """Serves the example lookup server on the pinned address; returns the requests it saw."""
    seen: list[httpx.Request] = []
    forward = httpx.AsyncClient(transport=httpx.ASGITransport(lookup_server.app), base_url="http://example")

    async def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        answer = await forward.post(request.url.path, content=request.content, headers=dict(request.headers))
        return httpx.Response(answer.status_code, content=answer.content, headers={"content-type": "application/json"})

    router = respx.mock(assert_all_called=False)
    router.post(scheme="https", host=PINNED).mock(side_effect=serve)
    with router:
        yield seen


def use_secret(monkeypatch, secret: str) -> None:
    monkeypatch.setenv("LOOKUP_SIGNING_SECRET", secret)


async def create(world: World, admin: dict[str, str], **body) -> dict:
    response = await world.client.put("/v1/integrations/lookup", json={"url": LOOKUP_URL} | body, headers=admin)
    assert response.status_code == 201, response.text
    return response.json()


async def target_of(world: World):
    async with tenant_tx(world.rw_engine, world.tenant_id) as conn:  # type: ignore[arg-type]
        return await load_lookup_target(conn)


async def audit_rows(world: World) -> list:
    async with tenant_tx(world.rw_engine, world.tenant_id) as conn:  # type: ignore[arg-type]
        found = await conn.execute(
            select(AuditLog).where(AuditLog.action.like("integration.lookup.%")).order_by(AuditLog.id)
        )
        return list(found.all())


async def secret_ids(world: World) -> set[UUID]:
    async with tenant_tx(world.rw_engine, world.tenant_id) as conn:  # type: ignore[arg-type]
        return set((await conn.execute(select(Secret.id).where(Secret.purpose == "lookup"))).scalars())


async def test_create_returns_signing_secret_once(world):
    admin = await world.session("admin")
    created = await create(world, admin, auth=BEARER)
    assert created["signing_secret"].startswith("whsec_")
    assert created["url"] == LOOKUP_URL
    assert (created["auth_type"], created["header_name"]) == ("bearer", None)
    assert (created["enabled"], created["conformance_passed_at"]) == (False, None)
    assert "token" not in json.dumps(created)

    fetched = await world.client.get("/v1/integrations/lookup", headers=admin)
    assert fetched.status_code == 200
    assert fetched.json()["signing_secret"] is None
    again = await world.client.put("/v1/integrations/lookup", json={"url": LOOKUP_URL, "auth": BEARER}, headers=admin)
    assert again.status_code == 200
    assert again.json()["signing_secret"] is None
    assert again.json()["id"] == created["id"]
    assert len(await secret_ids(world)) == 2


async def test_editor_cannot_configure_lookup(world):
    admin, editor = await world.session("admin"), await world.session("editor")
    await create(world, admin)
    calls = [
        world.client.put("/v1/integrations/lookup", json={"url": OTHER_URL}, headers=editor),
        world.client.post("/v1/integrations/lookup/test", headers=editor),
        world.client.post("/v1/integrations/lookup/signing-secret", headers=editor),
        world.client.delete("/v1/integrations/lookup", headers=editor),
    ]
    for call in calls:
        response = await call
        assert (response.status_code, response.json()["code"]) == (403, "role_insufficient"), response.request.url
    readable = await world.client.get("/v1/integrations/lookup", headers=editor)
    assert readable.status_code == 200
    assert readable.json()["url"] == LOOKUP_URL


async def test_private_url_is_unsafe_url(world):
    admin = await world.session("admin")
    with respx.mock(assert_all_called=False) as router:
        response = await world.client.put(
            "/v1/integrations/lookup", json={"url": "https://private.example.test/lookup"}, headers=admin
        )
    assert not router.calls
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "unsafe_url"
    assert body["message"] == "private.example.test resolves to a blocked address 10.0.0.5"
    assert body["errors"] == [{"loc": ["body", "url"], "msg": body["message"], "type": "unsafe_url"}]
    missing = await world.client.get("/v1/integrations/lookup", headers=admin)
    assert (missing.status_code, missing.json()["code"]) == (404, "not_found")


async def test_test_connection_pass_enables_the_integration(world, example, monkeypatch):
    admin = await world.session("admin")
    created = await create(world, admin, auth=BEARER)
    assert await target_of(world) is None
    use_secret(monkeypatch, created["signing_secret"])

    response = await world.client.post("/v1/integrations/lookup/test", headers=admin)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["passed"] is True, report
    assert len(report["cases"]) == CASES
    assert len(example) == CASES
    assert {r.headers["authorization"] for r in example} == {f"Bearer {TOKEN}"}
    assert {r.headers["host"] for r in example} == {"crm.example.test"}

    view = (await world.client.get("/v1/integrations/lookup", headers=admin)).json()
    assert view["enabled"] is True and view["conformance_passed_at"] is not None
    target = await target_of(world)
    assert target is not None
    assert (target.url, target.auth_type, str(target.integration_id)) == (LOOKUP_URL, "bearer", created["id"])
    assert len(target.signing_secrets) == 1 and target.auth_secret is not None


async def test_failed_test_connection_keeps_a_live_integration(world, example, monkeypatch):
    admin = await world.session("admin")
    created = await create(world, admin)
    use_secret(monkeypatch, "whsec_not_the_integration_secret")
    report = (await world.client.post("/v1/integrations/lookup/test", headers=admin)).json()
    assert report["passed"] is False
    assert not next(c for c in report["cases"] if c["name"] == "signed_request_schema_valid")["passed"]
    assert (await world.client.get("/v1/integrations/lookup", headers=admin)).json()["enabled"] is False

    use_secret(monkeypatch, created["signing_secret"])
    assert (await world.client.post("/v1/integrations/lookup/test", headers=admin)).json()["passed"] is True
    use_secret(monkeypatch, "whsec_not_the_integration_secret")
    failed = await world.client.post("/v1/integrations/lookup/test", headers=admin)
    assert (failed.status_code, failed.json()["passed"]) == (200, False)
    view = (await world.client.get("/v1/integrations/lookup", headers=admin)).json()
    assert view["enabled"] is True and view["conformance_passed_at"] is not None
    assert await target_of(world) is not None
    assert [row.after["passed"] for row in await audit_rows(world) if row.action == "integration.lookup.tested"] == [
        False,
        True,
        False,
    ]


async def test_missing_signing_secret_row_is_404_not_500(world):
    admin = await world.session("admin")
    await create(world, admin)
    async with tenant_tx(world.rw_engine, world.tenant_id) as conn:  # type: ignore[arg-type]
        await conn.execute(delete(Secret).where(Secret.purpose == "lookup"))
    with capture_logs() as logs:
        response = await world.client.post("/v1/integrations/lookup/test", headers=admin)
    assert (response.status_code, response.json()["code"]) == (404, "not_found")
    assert [log["event"] for log in logs if log["event"] == "lookup_secret_missing"] == ["lookup_secret_missing"]


async def test_a_second_test_connection_while_one_runs_is_409(world, pg):
    admin = await world.session("admin")
    await create(world, admin)
    async with world.rw_engine.connect() as holder:  # type: ignore[attr-defined]
        key = {"key": f"{TEST_LOCK_KEY}{world.tenant_id}"}
        await holder.execute(text("select pg_advisory_lock(hashtextextended(:key, 0))"), key)
        await holder.commit()
        try:
            busy = await world.client.post("/v1/integrations/lookup/test", headers=admin)
        finally:
            await holder.execute(text("select pg_advisory_unlock(hashtextextended(:key, 0))"), key)
            await holder.commit()
    assert (busy.status_code, busy.json()["code"]) == (409, "test_running")


async def test_test_connection_has_an_overall_deadline(world, monkeypatch):
    admin = await world.session("admin")
    await create(world, admin)

    async def hang(*args, **kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr("kahiye.api.integrations.run_conformance", hang)
    monkeypatch.setattr("kahiye.api.integrations.CASE_TIMEOUT_S", 0.01)
    monkeypatch.setattr("kahiye.api.integrations.TEST_MARGIN_S", 0.1)
    response = await asyncio.wait_for(world.client.post("/v1/integrations/lookup/test", headers=admin), 2)
    assert (response.status_code, response.json()["code"]) == (504, "test_timeout")
    [tested] = [row for row in await audit_rows(world) if row.action == "integration.lookup.tested"]
    assert tested.after["passed"] is False and "longer than" in tested.after["error"]
    retry = await asyncio.wait_for(world.client.post("/v1/integrations/lookup/test", headers=admin), 2)
    assert retry.status_code == 504, "the lock is released after a timeout"


async def test_test_connection_without_integration_is_404(world):
    admin = await world.session("admin")
    response = await world.client.post("/v1/integrations/lookup/test", headers=admin)
    assert (response.status_code, response.json()["code"]) == (404, "not_found")


async def test_url_change_disables_until_retested(world, example, monkeypatch):
    admin = await world.session("admin")
    created = await create(world, admin, auth=BEARER)
    use_secret(monkeypatch, created["signing_secret"])

    async def passing() -> None:
        assert (await world.client.post("/v1/integrations/lookup/test", headers=admin)).json()["passed"] is True
        assert await target_of(world) is not None

    await passing()
    same = await world.client.put("/v1/integrations/lookup", json={"url": LOOKUP_URL, "auth": BEARER}, headers=admin)
    assert same.json()["enabled"] is True
    assert await target_of(world) is not None

    moved = await world.client.put("/v1/integrations/lookup", json={"url": OTHER_URL, "auth": BEARER}, headers=admin)
    assert moved.status_code == 200
    assert (moved.json()["enabled"], moved.json()["conformance_passed_at"]) == (False, None)
    assert await target_of(world) is None

    await passing()
    rekeyed = await world.client.put(
        "/v1/integrations/lookup",
        json={"url": OTHER_URL, "auth": {"type": "bearer", "token": NEW_TOKEN}},
        headers=admin,
    )
    assert (rekeyed.json()["enabled"], rekeyed.json()["conformance_passed_at"]) == (False, None)
    assert len(await secret_ids(world)) == 2


async def test_blank_token_keeps_the_stored_token(world, example, monkeypatch):
    admin = await world.session("admin")
    header = {"type": "header", "header_name": "X-Api-Key"}
    refused = await world.client.put("/v1/integrations/lookup", json={"url": LOOKUP_URL, "auth": header}, headers=admin)
    assert (refused.status_code, refused.json()["code"]) == (422, "token_required")
    assert refused.json()["errors"][0]["loc"] == ["body", "auth", "token"]

    created = await create(world, admin, auth=header | {"token": TOKEN})
    use_secret(monkeypatch, created["signing_secret"])
    moved = await world.client.put("/v1/integrations/lookup", json={"url": OTHER_URL, "auth": header}, headers=admin)
    assert (moved.status_code, moved.json()["code"]) == (422, "token_required"), "an origin change needs the token"
    for other_origin in ("https://crm.example.test:8443/lookup", "https://CRM2.example.test/lookup"):
        refused = await world.client.put(
            "/v1/integrations/lookup", json={"url": other_origin, "auth": header}, headers=admin
        )
        assert refused.json()["code"] == "token_required", other_origin
    kept = await world.client.put(
        "/v1/integrations/lookup", json={"url": SAME_ORIGIN_URL, "auth": header}, headers=admin
    )
    assert kept.status_code == 200, kept.text
    renamed = await world.client.put(
        "/v1/integrations/lookup",
        json={"url": SAME_ORIGIN_URL, "auth": header | {"header_name": "X-Key"}},
        headers=admin,
    )
    assert (renamed.status_code, renamed.json()["header_name"]) == (200, "X-Key")
    assert len(await secret_ids(world)) == 2
    assert (await world.client.post("/v1/integrations/lookup/test", headers=admin)).status_code == 200
    assert {r.headers["x-key"] for r in example} == {TOKEN}

    retyped = await world.client.put(
        "/v1/integrations/lookup", json={"url": SAME_ORIGIN_URL, "auth": {"type": "bearer"}}, headers=admin
    )
    assert (retyped.status_code, retyped.json()["code"]) == (422, "token_required")
    rekeyed = await world.client.put(
        "/v1/integrations/lookup", json={"url": OTHER_URL, "auth": header | {"token": NEW_TOKEN}}, headers=admin
    )
    assert rekeyed.status_code == 200, "a new token may go to a new origin"


async def test_rotate_keeps_current_and_previous_and_delete_removes_secrets(world):
    admin = await world.session("admin")
    created = await create(world, admin, auth={"type": "header", "header_name": "X-Api-Key", "token": TOKEN})
    rotated = await world.client.post("/v1/integrations/lookup/signing-secret", headers=admin)
    assert rotated.status_code == 200
    second = rotated.json()["signing_secret"]
    assert second.startswith("whsec_") and second != created["signing_secret"]
    third = (await world.client.post("/v1/integrations/lookup/signing-secret", headers=admin)).json()["signing_secret"]
    assert third != second
    async with tenant_tx(world.rw_engine, world.tenant_id) as conn:  # type: ignore[arg-type]
        kept = await conn.scalar(select(Integration.signing_secret_ids))
    assert kept is not None and len(kept) == 2
    assert len(await secret_ids(world)) == 3

    deleted = await world.client.delete("/v1/integrations/lookup", headers=admin)
    assert deleted.status_code == 204
    assert await secret_ids(world) == set()
    assert (await world.client.get("/v1/integrations/lookup", headers=admin)).status_code == 404
    assert (await world.client.delete("/v1/integrations/lookup", headers=admin)).status_code == 404
    rotate_missing = await world.client.post("/v1/integrations/lookup/signing-secret", headers=admin)
    assert rotate_missing.status_code == 404


async def test_gate_off_refuses_lookup_configuration(gated):
    admin = await gated.session("admin")
    calls = [
        gated.client.get("/v1/integrations/lookup", headers=admin),
        gated.client.put("/v1/integrations/lookup", json={"url": LOOKUP_URL}, headers=admin),
        gated.client.post("/v1/integrations/lookup/test", headers=admin),
        gated.client.post("/v1/integrations/lookup/signing-secret", headers=admin),
        gated.client.delete("/v1/integrations/lookup", headers=admin),
    ]
    for call in calls:
        response = await call
        body = response.json()
        assert (response.status_code, body["code"]) == (403, "personal_data_disabled"), response.request.url
        assert body["message"] == GATE_MESSAGE
    async with tenant_tx(gated.rw_engine, gated.tenant_id) as conn:  # type: ignore[arg-type]
        assert (await conn.execute(select(Integration.id))).first() is None


async def test_audit_never_holds_the_auth_token(world, example, monkeypatch):
    admin = await world.session("admin")
    created = await create(world, admin, auth={"type": "header", "header_name": "X-Api-Key", "token": TOKEN})
    use_secret(monkeypatch, created["signing_secret"])
    await world.client.put(
        "/v1/integrations/lookup",
        json={"url": OTHER_URL, "auth": {"type": "bearer", "token": NEW_TOKEN}},
        headers=admin,
    )
    rotated = (await world.client.post("/v1/integrations/lookup/signing-secret", headers=admin)).json()
    await world.client.post("/v1/integrations/lookup/test", headers=admin)
    await world.client.delete("/v1/integrations/lookup", headers=admin)

    rows = await audit_rows(world)
    assert [row.action for row in rows] == [
        "integration.lookup.created",
        "integration.lookup.updated",
        "integration.lookup.secret_rotated",
        "integration.lookup.tested",
        "integration.lookup.deleted",
    ]
    dumped = json.dumps([[row.before, row.after] for row in rows])
    for secret in (TOKEN, NEW_TOKEN, created["signing_secret"], rotated["signing_secret"]):
        assert secret not in dumped
    assert rows[0].after == {"url": LOOKUP_URL, "auth_type": "header", "header_name": "X-Api-Key"}
    assert rows[1].before == rows[0].after
    assert rows[1].after == {"url": OTHER_URL, "auth_type": "bearer", "header_name": None, "auth_token_changed": True}


async def test_token_only_change_is_audited_as_a_flag(world):
    admin = await world.session("admin")
    await create(world, admin, auth=BEARER)
    await world.client.put(
        "/v1/integrations/lookup",
        json={"url": LOOKUP_URL, "auth": {"type": "bearer", "token": NEW_TOKEN}},
        headers=admin,
    )
    await world.client.put("/v1/integrations/lookup", json={"url": OTHER_URL, "auth": BEARER}, headers=admin)
    same_origin = "https://crm2.example.test/v2/lookup"
    await world.client.put(
        "/v1/integrations/lookup", json={"url": same_origin, "auth": {"type": "bearer"}}, headers=admin
    )
    rows = [row for row in await audit_rows(world) if row.action == "integration.lookup.updated"]
    public = {"url": LOOKUP_URL, "auth_type": "bearer", "header_name": None}
    assert rows[0].before == public
    assert rows[0].after == public | {"auth_token_changed": True}
    assert rows[1].after == public | {"url": OTHER_URL, "auth_token_changed": True}
    assert rows[2].after == public | {"url": same_origin}
    assert NEW_TOKEN not in json.dumps([row.after for row in rows])


async def test_lookup_target_logs_the_missing_secret_id(world, example, monkeypatch):
    admin = await world.session("admin")
    created = await create(world, admin, auth=BEARER)
    use_secret(monkeypatch, created["signing_secret"])
    assert (await world.client.post("/v1/integrations/lookup/test", headers=admin)).json()["passed"] is True
    async with tenant_tx(world.rw_engine, world.tenant_id) as conn:  # type: ignore[arg-type]
        auth = await conn.scalar(select(Integration.auth))
        assert auth is not None
        await conn.execute(delete(Secret).where(Secret.id == UUID(auth["secret_id"])))
    with capture_logs() as logs:
        assert await target_of(world) is None
    [log] = [log for log in logs if log["event"] == "lookup_secret_missing"]
    assert log["secret_id"] == auth["secret_id"]


async def test_contract_test_cli_integration_marks_a_pass(world, example, monkeypatch, cli_env):
    admin = await world.session("admin")
    created = await create(world, admin, auth=BEARER)
    use_secret(monkeypatch, created["signing_secret"])
    monkeypatch.setenv("KAHIYE_DEV_KMS_KEY", KEY)
    monkeypatch.setattr("kahiye.cli.SafeHttp", lambda http, **kw: SafeHttp(http, resolver=safe_dns, **kw))
    runner = CliRunner()
    base = ["contract-test", "lookup", "--tenant", world.slug, "--integration", created["id"]]

    wrong = await asyncio.to_thread(runner.invoke, cli_app, [*base, "--url", OTHER_URL])
    assert wrong.exit_code == 1
    assert "does not match" in wrong.stderr

    result = await asyncio.to_thread(runner.invoke, cli_app, [*base, "--url", LOOKUP_URL])
    assert result.exit_code == 0, result.output
    assert len([line for line in result.stdout.splitlines() if line.startswith("PASS ")]) == CASES
    assert {r.headers["authorization"] for r in example} == {f"Bearer {TOKEN}"}
    assert await target_of(world) is not None


async def test_a_pass_for_a_url_changed_mid_test_enables_nothing(world, monkeypatch):
    admin = await world.session("admin")
    await create(world, admin)
    tested = await load_lookup_test(world.rw_engine, LocalKms(base64.b64decode(KEY)), world.tenant_id)  # type: ignore[arg-type]
    assert tested is not None and tested.headers == {}
    await world.client.put("/v1/integrations/lookup", json={"url": OTHER_URL}, headers=admin)
    passed = ConformanceReport([CaseResult("signed_request_schema_valid", True, "ok")])
    await mark_conformance(world.rw_engine, world.tenant_id, tested.integration_id, passed, tested=tested)  # type: ignore[arg-type]
    assert await target_of(world) is None
    await mark_conformance(world.rw_engine, world.tenant_id, tested.integration_id, passed)  # type: ignore[arg-type]
    target = await target_of(world)
    assert target is not None and target.url == OTHER_URL


async def test_a_pass_for_a_token_changed_mid_test_enables_nothing(world):
    admin = await world.session("admin")
    await create(world, admin, auth=BEARER)
    tested = await load_lookup_test(world.rw_engine, LocalKms(base64.b64decode(KEY)), world.tenant_id)  # type: ignore[arg-type]
    assert tested is not None and tested.headers == {"Authorization": f"Bearer {TOKEN}"}
    rekey = {"url": LOOKUP_URL, "auth": {"type": "bearer", "token": NEW_TOKEN}}
    assert (await world.client.put("/v1/integrations/lookup", json=rekey, headers=admin)).status_code == 200
    passed = ConformanceReport([CaseResult("signed_request_schema_valid", True, "ok")])
    await mark_conformance(world.rw_engine, world.tenant_id, tested.integration_id, passed, tested=tested)  # type: ignore[arg-type]
    assert await target_of(world) is None
    assert not [row for row in await audit_rows(world) if row.action == "integration.lookup.tested"]
