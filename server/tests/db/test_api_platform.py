from collections.abc import AsyncIterator
from uuid import UUID

import procrastinate
import pytest
from api_harness import ApiClient, api_client, make_api_deps, sign_in, unique
from factories import insert_tenant
from sqlalchemy import select

from kahiye.core.db import tenant_tx
from kahiye.core.models.tenancy import AuditLog, Membership, Tenant
from kahiye.jobs import app as jobs_app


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


def body(slug: str, owner: str) -> dict:
    return {
        "slug": slug,
        "legal_name": "Acme Pvt Ltd",
        "sector": "other",
        "timezone": "Asia/Kolkata",
        "default_locale": "hi-IN",
        "owner_email": owner,
    }


async def admin(client, auth_engine, rw_engine):
    return await sign_in(
        client, auth_engine, rw_engine, email=f"{unique('pa')}@x.test", role=None, tenant_id=None, platform_admin=True
    )


async def audit(rw_engine, tid):
    async with tenant_tx(rw_engine, tid) as conn:
        return list((await conn.execute(select(AuditLog).order_by(AuditLog.created_at, AuditLog.id))).all())


async def test_only_platform_admins_create_tenants(client, auth_engine, rw_engine):
    tid = (await insert_tenant(rw_engine, slug=unique("t"))).tenant_id
    owner = await sign_in(client, auth_engine, rw_engine, email=f"{unique('o')}@x.test", role="owner", tenant_id=tid)
    slug = unique("acme").replace("-", "_")
    refused = await client.post("/v1/platform/tenants", json=body(slug, "a@x.test"), headers=owner.headers(True))
    assert (refused.status_code, refused.json()["code"]) == (403, "platform_admin_required")
    assert (await client.get("/v1/platform/tenants", headers=owner.headers(False))).status_code == 403
    patch = await client.patch(f"/v1/platform/tenants/{tid}", json={"status": "frozen"}, headers=owner.headers(True))
    assert patch.status_code == 403
    anonymous = await client.post("/v1/platform/tenants", json=body(slug, "a@x.test"))
    assert anonymous.status_code == 401


async def test_platform_tenant_create_invites_owner_and_audits(client, auth_engine, rw_engine):
    pa = await admin(client, auth_engine, rw_engine)
    slug = unique("acme").replace("-", "_")
    owner = f"{unique('own')}@x.test"
    response = await client.post("/v1/platform/tenants", json=body(slug, owner.upper()), headers=pa.headers(True))
    view = response.json()
    assert response.status_code == 201
    assert (view["slug"], view["status"], view["personal_data_enabled"]) == (slug, "active", False)
    assert (view["owner"]["email"], view["email_sent"]) == (owner, True)
    [sent] = client.deps.email.sent
    assert (sent.to, "http://localhost:3000/invite/" in sent.text, "Acme Pvt Ltd" in sent.subject) == (
        owner,
        True,
        True,
    )
    tid = view["id"]
    rows = await audit(rw_engine, UUID(tid))
    assert [(r.action, r.actor_kind, r.actor_id) for r in rows] == [
        ("tenant.created", "platform_admin", pa.user_id),
        ("member.invited", "platform_admin", pa.user_id),
    ]
    async with tenant_tx(rw_engine, UUID(tid)) as conn:
        assert (await conn.scalar(select(Membership.role))) == "owner"
    dup = await client.post("/v1/platform/tenants", json=body(slug, owner), headers=pa.headers(True))
    assert (dup.status_code, dup.json()["code"]) == (409, "slug_taken")
    bad = await client.post("/v1/platform/tenants", json=body("Bad Slug", owner), headers=pa.headers(True))
    assert bad.status_code == 422
    for reserved in ("admin", "login", "t"):
        refused = await client.post("/v1/platform/tenants", json=body(reserved, owner), headers=pa.headers(True))
        assert (refused.status_code, refused.json()["code"]) == (422, "validation_failed")
        assert refused.json()["errors"][0]["loc"] == ["body", "slug"]
    listed = await client.get("/v1/platform/tenants", headers=pa.headers(False))
    assert slug in [t["slug"] for t in listed.json()]


async def test_platform_patch_changes_status_and_personal_data_with_audit(client, auth_engine, rw_engine):
    pa = await admin(client, auth_engine, rw_engine)
    tid = (await insert_tenant(rw_engine, slug=unique("t"))).tenant_id
    h = pa.headers(True)
    r = await client.patch(f"/v1/platform/tenants/{tid}", json={"status": "suspended"}, headers=h)
    assert (r.status_code, r.json()["status"]) == (200, "suspended")
    r = await client.patch(f"/v1/platform/tenants/{tid}", json={"personal_data_enabled": True}, headers=h)
    assert r.json()["personal_data_enabled"] is True
    await client.patch(f"/v1/platform/tenants/{tid}", json={"status": "frozen"}, headers=h)
    rows = await audit(rw_engine, tid)
    assert [(r.action, r.actor_kind) for r in rows] == [
        ("tenant.status_changed", "platform_admin"),
        ("tenant.personal_data_changed", "platform_admin"),
        ("tenant.status_changed", "platform_admin"),
    ]
    assert (rows[0].before, rows[0].after) == ({"status": "active"}, {"status": "suspended"})
    assert (rows[1].before, rows[1].after) == ({"personal_data_enabled": False}, {"personal_data_enabled": True})
    async with tenant_tx(rw_engine, tid) as conn:
        assert (await conn.scalar(select(Tenant.status))) == "frozen"
    again = await client.patch(f"/v1/platform/tenants/{tid}", json={"status": "frozen"}, headers=h)
    assert again.status_code == 200 and len(await audit(rw_engine, tid)) == 3
    missing = await client.patch(f"/v1/platform/tenants/{pa.user_id}", json={"status": "active"}, headers=h)
    assert (missing.status_code, missing.json()["code"]) == (404, "tenant_not_found")
    invalid = await client.patch(f"/v1/platform/tenants/{tid}", json={"status": "gone"}, headers=h)
    assert invalid.status_code == 422


async def test_bad_owner_email_leaves_no_tenant_and_a_retry_succeeds(client, auth_engine, rw_engine):
    pa = await admin(client, auth_engine, rw_engine)
    slug = unique("acme").replace("-", "_")
    bad = await client.post("/v1/platform/tenants", json=body(slug, "not-an-email"), headers=pa.headers(True))
    assert (bad.status_code, bad.json()["code"]) == (422, "validation_failed")
    listed = await client.get("/v1/platform/tenants", headers=pa.headers(False))
    assert slug not in [t["slug"] for t in listed.json()]
    good = await client.post("/v1/platform/tenants", json=body(slug, f"{unique('o')}@x.test"), headers=pa.headers(True))
    assert good.status_code == 201


async def test_platform_writes_need_csrf(client, auth_engine, rw_engine):
    pa = await admin(client, auth_engine, rw_engine)
    response = await client.post("/v1/platform/tenants", json=body("acme_x", "a@x.test"), headers=pa.headers(False))
    assert (response.status_code, response.json()["code"]) == (403, "csrf_failed")


async def test_an_owner_invite_failure_leaves_no_tenant_and_a_retry_succeeds(
    client, auth_engine, rw_engine, monkeypatch
):
    pa = await admin(client, auth_engine, rw_engine)
    slug = unique("acme").replace("-", "_")
    owner = f"{unique('own')}@x.test"

    async def broken(*args, **kwargs):
        raise RuntimeError("auth database unavailable")

    monkeypatch.setattr("kahiye.auth.service.issue_invite", broken)
    failed = await client.post("/v1/platform/tenants", json=body(slug, owner), headers=pa.headers(True))
    assert (failed.status_code, failed.json()["code"]) == (500, "internal_error")
    listed = await client.get("/v1/platform/tenants", headers=pa.headers(False))
    assert slug not in [t["slug"] for t in listed.json()]
    assert client.deps.email.sent == []
    monkeypatch.undo()
    retried = await client.post("/v1/platform/tenants", json=body(slug, owner), headers=pa.headers(True))
    assert (retried.status_code, retried.json()["owner"]["email"]) == (201, owner)
