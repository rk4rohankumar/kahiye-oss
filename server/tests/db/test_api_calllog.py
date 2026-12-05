from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import procrastinate
import pytest
from api_harness import NOW, ApiClient, Browser, api_client, make_api_deps, sign_in, unique
from engine_harness import engine_settings
from factories import insert_call, insert_tenant
from sqlalchemy import func, insert, select

from kahiye.api.permissions import Role
from kahiye.core.audit import SYSTEM, Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import CallEvent, CallSnapshot, CallTurn
from kahiye.core.models.tenancy import AuditLog
from kahiye.jobs import app as jobs_app
from kahiye.tenants.calllog import encode_cursor

ROLES: tuple[Role, ...] = ("owner", "admin", "analyst", "editor", "viewer")
CONTEXT = {"messages": [{"role": "system", "content": "Hello Asha, your plan renews today"}]}
PLAN = {"role_message": "You are a polite agent", "plan_schema_version": 1}


@dataclass
class World:
    client: ApiClient
    tenant_id: UUID
    other_tenant_id: UUID
    agent_version_id: UUID
    calls: list[UUID]
    uploaded: UUID
    declined: UUID
    foreign: UUID
    users: dict[str, Browser]


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


async def seed_call_detail(rw_engine, tenant_id: UUID, call_id: UUID, *, secret: str) -> None:
    async with tenant_tx(rw_engine, tenant_id) as conn:
        await conn.execute(
            insert(CallTurn).values(
                id=new_id(),
                tenant_id=tenant_id,
                call_id=call_id,
                seq=1,
                role="assistant",
                source="llm",
                spoken_text=secret,
            )
        )
        await conn.execute(
            insert(CallEvent).values(
                id=new_id(), tenant_id=tenant_id, call_id=call_id, seq=1, type="llm.context_initial", payload=CONTEXT
            )
        )
        await conn.execute(
            insert(CallSnapshot).values(
                call_id=call_id,
                tenant_id=tenant_id,
                compiled=PLAN,
                config_hash="sha256:" + "0" * 64,
                plan_schema_version=1,
            )
        )


@pytest.fixture
async def world(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[World]:
    settings = engine_settings(
        pg,
        csrf_key="AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA=",
        auth_database_url=pg.app_auth_dsn,
        s3_endpoint_url="http://storage.example.test:9000",
        AWS_ACCESS_KEY_ID="test-key",
        AWS_SECRET_ACCESS_KEY="test-secret",
    )
    deps = make_api_deps(pg, rw_engine, auth_engine, jobs, settings=settings)
    async with api_client(deps) as client:
        mine = await insert_tenant(rw_engine, slug=unique("t"))
        theirs = await insert_tenant(rw_engine, slug=unique("o"))
        tid = mine.tenant_id
        calls = [
            await insert_call(
                rw_engine,
                tid,
                agent_version_id=mine.agent_version_id,
                status="ended",
                direction="inbound" if n == 0 else "outbound",
                requested_at=NOW - timedelta(minutes=(0 if n else 1)),
                from_e164="+919000000021",
                to_e164="+919000000022",
            )
            for n in range(3)
        ]
        uploaded = await insert_call(
            rw_engine,
            tid,
            status="ended",
            recording_status="uploaded",
            recording_key=f"{tid}/2026/10/22/rec.wav",
            requested_at=NOW - timedelta(hours=1),
        )
        declined = await insert_call(
            rw_engine, tid, status="ended", recording_status="declined", requested_at=NOW - timedelta(hours=2)
        )
        foreign = await insert_call(
            rw_engine,
            theirs.tenant_id,
            status="ended",
            recording_status="uploaded",
            recording_key=f"{theirs.tenant_id}/rec.wav",
        )
        for call_id in (*calls, uploaded, declined):
            await seed_call_detail(rw_engine, tid, call_id, secret="my plan renews today")
        await seed_call_detail(rw_engine, theirs.tenant_id, foreign, secret="OTHER TENANT SECRET")
        users = {
            role: await sign_in(
                client, auth_engine, rw_engine, email=f"{unique(role)}@x.test", role=role, tenant_id=tid
            )
            for role in ROLES
        }
        yield World(client, tid, theirs.tenant_id, mine.agent_version_id, calls, uploaded, declined, foreign, users)


def headers(world: World, role: Role, unsafe: bool = False) -> dict[str, str]:
    return world.users[role].headers(unsafe)


async def audit_rows(rw_engine, tenant_id: UUID, action: str) -> list:
    async with tenant_tx(rw_engine, tenant_id) as conn:
        return list((await conn.execute(select(AuditLog).where(AuditLog.action == action))).all())


async def test_calls_page_newest_first_with_cursor(world):
    first = await world.client.get("/v1/calls?limit=2", headers=headers(world, "viewer"))
    assert first.status_code == 200, first.text
    page = first.json()
    assert len(page["items"]) == 2 and page["next_cursor"]
    second = await world.client.get(f"/v1/calls?limit=2&cursor={page['next_cursor']}", headers=headers(world, "viewer"))
    rest = second.json()
    assert len(rest["items"]) == 2
    everything = [c["id"] for c in page["items"] + rest["items"]]
    assert len(set(everything)) == 4
    last = await world.client.get(f"/v1/calls?limit=2&cursor={rest['next_cursor']}", headers=headers(world, "viewer"))
    assert len(last.json()["items"]) == 1 and last.json()["next_cursor"] is None
    ids = everything + [c["id"] for c in last.json()["items"]]
    assert sorted(ids) == sorted(str(c) for c in [*world.calls, world.uploaded, world.declined])
    requested = [c["requested_at"] for c in page["items"] + rest["items"] + last.json()["items"]]
    assert requested == sorted(requested, reverse=True)
    assert str(world.foreign) not in ids


async def test_calls_page_filters_and_bounds(world):
    inbound = await world.client.get("/v1/calls?direction=inbound", headers=headers(world, "viewer"))
    assert [c["direction"] for c in inbound.json()["items"]] == ["inbound"]
    none = await world.client.get("/v1/calls?status=failed", headers=headers(world, "viewer"))
    assert none.json() == {"items": [], "next_cursor": None}
    for bad in ("limit=0", "limit=101", "cursor=not-a-cursor", "direction=sideways"):
        response = await world.client.get(f"/v1/calls?{bad}", headers=headers(world, "viewer"))
        assert response.status_code == 422, bad
    default = await world.client.get("/v1/calls", headers=headers(world, "viewer"))
    assert default.status_code == 200


async def test_viewer_sees_metadata_but_not_sensitive(world, rw_engine):
    call = world.calls[0]
    detail = await world.client.get(f"/v1/calls/{call}", headers=headers(world, "viewer"))
    assert detail.status_code == 200
    body = detail.json()
    assert body["id"] == str(call) and body["recording_status"] == "none" and body["webhook_deliveries"] == []
    assert "spoken_text" not in detail.text and "OTHER" not in detail.text
    for role in ("viewer", "editor"):
        assert (await world.client.get(f"/v1/calls/{call}/sensitive", headers=headers(world, role))).status_code == 403
        minted = await world.client.post(
            f"/v1/calls/{world.uploaded}/recording-url", headers=headers(world, role, True)
        )
        assert minted.status_code == 403
    assert await audit_rows(rw_engine, world.tenant_id, "call.viewed") == []


async def test_sensitive_view_is_audited_once_per_request(world, rw_engine):
    call = world.calls[0]
    readers: list[tuple[Role, int]] = [("analyst", 1), ("admin", 2), ("owner", 3)]
    for role, expected in readers:
        response = await world.client.get(f"/v1/calls/{call}/sensitive", headers=headers(world, role))
        assert response.status_code == 200, response.text
        assert len(await audit_rows(rw_engine, world.tenant_id, "call.viewed")) == expected
    rows = await audit_rows(rw_engine, world.tenant_id, "call.viewed")
    assert {(r.resource_type, r.resource_id, r.actor_id) for r in rows} == {
        ("call", str(call), world.users[role].user_id) for role in ("analyst", "admin", "owner")
    }


async def test_sensitive_includes_plan_and_context_initial(world):
    response = await world.client.get(f"/v1/calls/{world.calls[0]}/sensitive", headers=headers(world, "analyst"))
    body = response.json()
    assert body["compiled"] == PLAN
    assert [t["spoken_text"] for t in body["turns"]] == ["my plan renews today"]
    [event] = body["events"]
    assert (event["type"], event["payload"]) == ("llm.context_initial", CONTEXT)
    assert body["fields"] == {} and body["routing_trace"] is None


async def test_recording_url_expires_in_5_minutes_and_is_audited(world, rw_engine):
    response = await world.client.post(
        f"/v1/calls/{world.uploaded}/recording-url", headers=headers(world, "analyst", True)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    url = urlsplit(body["url"])
    query = parse_qs(url.query)
    assert query["X-Amz-Expires"] == ["300"] and "X-Amz-Signature" in query
    assert url.path.endswith(f"/{world.tenant_id}/2026/10/22/rec.wav")
    assert body["expires_at"].startswith("2026-10-22T10:05:00")
    [row] = await audit_rows(rw_engine, world.tenant_id, "call.recording_url_minted")
    assert row.resource_id == str(world.uploaded)
    assert "X-Amz-Signature" not in str(row.after) and "url" not in (row.after or {})


async def test_recording_unavailable_unless_uploaded(world, rw_engine):
    for call in (world.declined, world.calls[0]):
        response = await world.client.post(f"/v1/calls/{call}/recording-url", headers=headers(world, "admin", True))
        assert (response.status_code, response.json()["code"]) == (404, "no_recording")
    assert await audit_rows(rw_engine, world.tenant_id, "call.recording_url_minted") == []
    detail = await world.client.get(f"/v1/calls/{world.declined}", headers=headers(world, "viewer"))
    assert detail.json()["recording_status"] == "declined"


async def test_other_tenants_call_is_404(world, rw_engine):
    foreign = world.foreign
    assert (await world.client.get(f"/v1/calls/{foreign}", headers=headers(world, "owner"))).status_code == 404
    sensitive = await world.client.get(f"/v1/calls/{foreign}/sensitive", headers=headers(world, "owner"))
    assert sensitive.status_code == 404 and "OTHER TENANT SECRET" not in sensitive.text
    minted = await world.client.post(f"/v1/calls/{foreign}/recording-url", headers=headers(world, "owner", True))
    assert minted.status_code == 404
    assert await audit_rows(rw_engine, world.tenant_id, "call.viewed") == []
    async with tenant_tx(rw_engine, world.other_tenant_id) as conn:
        assert await conn.scalar(select(func.count()).select_from(AuditLog)) == 0
    assert (await world.client.get(f"/v1/calls/{new_id()}", headers=headers(world, "owner"))).status_code == 404


async def test_audit_page_filters_by_action_and_shows_actor_email(world):
    await world.client.get(f"/v1/calls/{world.calls[0]}/sensitive", headers=headers(world, "analyst"))
    await world.client.post(f"/v1/calls/{world.uploaded}/recording-url", headers=headers(world, "analyst", True))
    page = await world.client.get("/v1/audit?action=call.viewed", headers=headers(world, "admin"))
    assert page.status_code == 200, page.text
    [entry] = page.json()["items"]
    assert entry["action"] == "call.viewed" and entry["actor_kind"] == "user"
    assert entry["actor_email"].startswith("analyst-") and entry["resource_id"] == str(world.calls[0])
    everything = await world.client.get("/v1/audit?limit=1", headers=headers(world, "admin"))
    assert len(everything.json()["items"]) == 1 and everything.json()["next_cursor"]
    nxt = await world.client.get(
        f"/v1/audit?limit=1&cursor={everything.json()['next_cursor']}", headers=headers(world, "admin")
    )
    assert nxt.json()["items"][0]["id"] != everything.json()["items"][0]["id"]
    for role in ("analyst", "editor", "viewer"):
        assert (await world.client.get("/v1/audit", headers=headers(world, role))).status_code == 403
    assert (await world.client.get("/v1/audit?limit=101", headers=headers(world, "admin"))).status_code == 422


async def test_audit_page_shows_emails_only_for_user_actors(world, rw_engine):
    admin = world.users["admin"]
    async with tenant_tx(rw_engine, world.tenant_id) as conn:
        await write_audit(conn, world.tenant_id, Actor("platform_admin", admin.user_id), "probe.admin", "tenant", None)
        await write_audit(conn, world.tenant_id, Actor("user", admin.user_id), "probe.user", "tenant", None)
    items = (await world.client.get("/v1/audit", headers=headers(world, "admin"))).json()["items"]
    emails = {i["action"]: (i["actor_kind"], i["actor_email"]) for i in items if i["action"].startswith("probe.")}
    assert emails["probe.admin"] == ("platform_admin", None)
    assert emails["probe.user"][0] == "user" and emails["probe.user"][1].startswith("admin-")


async def test_audit_page_hides_other_tenants_and_refuses_naive_cursors(world, rw_engine):
    async with tenant_tx(rw_engine, world.other_tenant_id) as conn:
        await write_audit(conn, world.other_tenant_id, SYSTEM, "probe.foreign", "tenant", None)
    items = (await world.client.get("/v1/audit?limit=100", headers=headers(world, "admin"))).json()["items"]
    assert "probe.foreign" not in [i["action"] for i in items]
    naive = encode_cursor(datetime(2026, 10, 22, 10, 0), new_id())  # noqa: DTZ001
    for path in ("/v1/audit", "/v1/calls"):
        response = await world.client.get(f"{path}?cursor={naive}", headers=headers(world, "admin"))
        assert (response.status_code, response.json()["code"]) == (422, "validation_failed"), path


async def test_recording_key_outside_the_tenant_prefix_is_refused(world, rw_engine):
    stray = await insert_call(
        rw_engine,
        world.tenant_id,
        status="ended",
        recording_status="uploaded",
        recording_key=f"{world.other_tenant_id}/rec.wav",
    )
    response = await world.client.post(f"/v1/calls/{stray}/recording-url", headers=headers(world, "admin", True))
    assert (response.status_code, response.json()["code"]) == (404, "no_recording")
    assert await audit_rows(rw_engine, world.tenant_id, "call.recording_url_minted") == []
