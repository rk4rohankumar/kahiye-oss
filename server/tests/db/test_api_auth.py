import asyncio
import re
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import procrastinate
import pytest
from api_harness import (  # noqa: F401
    NOW,
    TEST_PASSWORD,
    ApiClient,
    api_client,
    make_api_deps,
    sign_in,
    unique,
)
from factories import insert_membership, insert_tenant, insert_user
from sqlalchemy import select, text
from structlog.testing import capture_logs

from kahiye.api.app import create_app, purge_loop
from kahiye.api.principal import User
from kahiye.auth import service, throttle
from kahiye.auth.passwords import hash_password
from kahiye.auth.sessions import create_session
from kahiye.core.db import tenant_tx
from kahiye.core.models.tenancy import AuditLog
from kahiye.jobs import app as jobs_app
from kahiye.tenants.api_keys import create_api_key
from kahiye.tenants.service import create_tenant
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import starter_persona

ID = "00000000-0000-4000-8000-000000000001"
APP_ORIGIN = "http://localhost:3000"


@pytest.fixture(scope="session")
def pw_hash() -> str:
    return asyncio.run(hash_password(TEST_PASSWORD))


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


async def tenant_id(rw_engine, status: str = "active"):
    return (await insert_tenant(rw_engine, slug=unique("t"), status=status)).tenant_id


async def audit(rw_engine, tid, action: str | None = None) -> list[Any]:
    async with tenant_tx(rw_engine, tid) as conn:
        query = select(AuditLog).order_by(AuditLog.created_at)
        if action:
            query = query.where(AuditLog.action == action)
        return list((await conn.execute(query)).all())


async def test_session_get_needs_no_csrf(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('v')}@x.test", role="viewer", tenant_id=tid)
    response = await client.get("/v1/agents", headers=me.headers(unsafe=False))
    assert (response.status_code, [a["slug"] for a in response.json()]) == (200, ["starter"])


async def test_cookie_mutation_without_csrf_is_403_before_body_validation(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('e')}@x.test", role="editor", tenant_id=tid)
    headers = me.headers(unsafe=False) | {"Content-Type": "text/plain"}
    response = await client.post("/api/v1/agents", content=b"not json at all", headers=headers)
    assert (response.status_code, response.json()["code"]) == (403, "csrf_failed")
    wrong = await client.post("/api/v1/agents", content=b"x", headers=headers | {"X-Kahiye-CSRF": "AAAA"})
    assert (wrong.status_code, wrong.json()["code"]) == (403, "csrf_failed")
    other = await sign_in(client, auth_engine, rw_engine, email=f"{unique('e')}@x.test", role="editor", tenant_id=tid)
    foreign = await client.post("/api/v1/agents", json={}, headers=me.headers(False) | {"X-Kahiye-CSRF": other.csrf})
    assert (foreign.status_code, foreign.json()["code"]) == (403, "csrf_failed")


async def test_valid_csrf_reaches_body_validation_on_every_unsafe_method(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('e')}@x.test", role="editor", tenant_id=tid)
    created = await client.post("/api/v1/agents", json={}, headers=me.headers(unsafe=True))
    assert (created.status_code, created.json()["code"]) == (422, "validation_failed")
    put = await client.put(f"/v1/agents/{ID}/draft", json={}, headers=me.headers(True) | {"If-Match": "1"})
    assert (put.status_code, put.json()["code"]) == (422, "validation_failed")
    assert (await client.put(f"/v1/agents/{ID}/draft", json={}, headers=me.headers(False))).status_code == 403


async def test_cookie_mutation_with_foreign_origin_is_403(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('e')}@x.test", role="editor", tenant_id=tid)
    headers = me.headers(unsafe=True)
    foreign = await client.post("/api/v1/agents", json={}, headers=headers | {"Origin": "http://localhost:4000"})
    assert (foreign.status_code, foreign.json()["code"]) == (403, "origin_refused")
    null = await client.post("/api/v1/agents", json={}, headers=headers | {"Origin": "null"})
    assert null.json()["code"] == "origin_refused"
    own = await client.post("/api/v1/agents", json={}, headers=headers | {"Origin": APP_ORIGIN})
    assert own.status_code == 422


async def test_cookie_and_bearer_together_is_400(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('e')}@x.test", role="editor", tenant_id=tid)
    headers = me.headers(unsafe=True) | {"Authorization": "Bearer kh_test_000000000000_x"}
    for response in (
        await client.get("/v1/agents", headers=headers),
        await client.post("/v1/agents", json={}, headers=headers),
    ):
        assert (response.status_code, response.json()["code"]) == (400, "ambiguous_credentials")


async def test_missing_tenant_header_is_400_and_non_member_is_403(client, auth_engine, rw_engine):
    mine, theirs = await tenant_id(rw_engine), await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('v')}@x.test", role="viewer", tenant_id=mine)
    headers = me.headers(unsafe=False)
    without = {k: v for k, v in headers.items() if k != "X-Kahiye-Tenant"}
    missing = await client.get("/v1/agents", headers=without)
    assert (missing.status_code, missing.json()["code"]) == (400, "tenant_required")
    malformed = await client.get("/v1/agents", headers=without | {"X-Kahiye-Tenant": "acme"})
    assert (malformed.status_code, malformed.json()["code"]) == (400, "tenant_required")
    foreign = await client.get("/v1/agents", headers=without | {"X-Kahiye-Tenant": str(theirs)})
    assert (foreign.status_code, foreign.json()["code"]) == (403, "not_a_member")
    unknown = await client.get("/v1/agents", headers=without | {"X-Kahiye-Tenant": ID})
    assert (unknown.status_code, unknown.json()["code"]) == (403, "not_a_member")


async def test_membership_removed_mid_session_is_refused(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('v')}@x.test", role="viewer", tenant_id=tid)
    assert (await client.get("/v1/agents", headers=me.headers(False))).status_code == 200
    async with tenant_tx(rw_engine, tid) as conn:
        await conn.execute(text("DELETE FROM app.memberships WHERE user_id = :u"), {"u": me.user_id})
    gone = await client.get("/v1/agents", headers=me.headers(False))
    assert (gone.status_code, gone.json()["code"]) == (403, "not_a_member")


async def test_viewer_publish_is_role_insufficient(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('v')}@x.test", role="viewer", tenant_id=tid)
    response = await client.post(f"/api/v1/agents/{ID}/publish", headers=me.headers(True) | {"If-Match": "1"})
    assert (response.status_code, response.json()["code"]) == (403, "role_insufficient")
    preview = await client.post("/v1/preview/call", json={"direction": "inbound"}, headers=me.headers(True))
    assert (preview.status_code, preview.json()["code"]) == (403, "role_insufficient")
    assert (await client.get("/v1/personas", headers=me.headers(False))).status_code == 200


async def test_editor_writes_are_audited_as_the_user(client, auth_engine, rw_engine):
    created = await create_tenant(
        rw_engine,
        slug=unique("t"),
        legal_name="Acme Pvt Ltd",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(brand={"hi-IN": "Acme"}),
    )
    me = await sign_in(
        client, auth_engine, rw_engine, email=f"{unique('e')}@x.test", role="editor", tenant_id=created.tenant_id
    )
    persona = starter_persona("hi-IN").model_copy(update={"display_name": "Asha"})
    body = {"slug": "asha", "name": "Asha", "config": persona.model_dump(mode="json")}
    response = await client.post("/api/v1/personas", json=body, headers=me.headers(unsafe=True))
    assert response.status_code == 201, response.text
    rows = await audit(rw_engine, created.tenant_id, "config.created")
    (row,) = [r for r in rows if r.actor_kind == "user"]
    assert (row.actor_id, str(row.ip)) == (me.user_id, "127.0.0.1")


async def test_platform_admin_access_writes_one_audit_row_per_request(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    admin = await sign_in(
        client, auth_engine, rw_engine, email=f"{unique('pa')}@x.test", role=None, tenant_id=tid, platform_admin=True
    )
    assert await audit(rw_engine, tid, "platform_admin.access") == []
    assert (await client.get("/v1/agents", headers=admin.headers(False))).status_code == 200
    (first,) = await audit(rw_engine, tid, "platform_admin.access")
    assert (first.actor_kind, first.actor_id, first.after) == (
        "platform_admin",
        admin.user_id,
        {"method": "GET", "path": "/v1/agents"},
    )
    assert (await client.get("/api/v1/personas", headers=admin.headers(False))).status_code == 200
    rows = await audit(rw_engine, tid, "platform_admin.access")
    assert [r.after["path"] for r in rows] == ["/v1/agents", "/api/v1/personas"]
    unknown = await client.get("/v1/agents", headers=admin.headers(False) | {"X-Kahiye-Tenant": ID})
    assert unknown.status_code == 404


async def test_platform_admin_acts_as_owner_and_is_audited_even_as_a_member(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    admin = await sign_in(
        client, auth_engine, rw_engine, email=f"{unique('pa')}@x.test", role=None, tenant_id=tid, platform_admin=True
    )
    created = await client.post("/v1/agents", json={}, headers=admin.headers(True))
    assert created.status_code == 422
    member = await sign_in(
        client,
        auth_engine,
        rw_engine,
        email=f"{unique('pm')}@x.test",
        role="viewer",
        tenant_id=tid,
        platform_admin=True,
    )
    before = len(await audit(rw_engine, tid, "platform_admin.access"))
    assert (await client.get("/v1/agents", headers=member.headers(False))).status_code == 200
    rows = await audit(rw_engine, tid, "platform_admin.access")
    assert len(rows) == before + 1
    assert (rows[-1].actor_kind, rows[-1].actor_id) == ("platform_admin", member.user_id)
    acted = await client.post(f"/v1/agents/{ID}/publish", headers=member.headers(True) | {"If-Match": "1"})
    assert acted.json()["code"] != "role_insufficient"
    members = await client.get("/v1/members", headers=member.headers(False))
    assert members.status_code == 200


async def test_frozen_tenant_refuses_session_writes(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine, "frozen")
    owner = await sign_in(client, auth_engine, rw_engine, email=f"{unique('o')}@x.test", role="owner", tenant_id=tid)
    refused = await client.post("/v1/agents", json={}, headers=owner.headers(True))
    assert (refused.status_code, refused.json()["code"]) == (403, "tenant_frozen")
    assert (await client.get("/v1/agents", headers=owner.headers(False))).status_code == 200


async def test_frozen_tenant_refuses_api_key_writes_but_not_reads(client, rw_engine):
    tid = await tenant_id(rw_engine, "frozen")
    key = await create_api_key(rw_engine, tid, name="k", scopes=("config:write", "calls:write"), env="test")
    headers = {"Authorization": f"Bearer {key.token}"}
    refused = await client.post("/v1/agents", json={}, headers=headers)
    assert (refused.status_code, refused.json()["code"]) == (403, "tenant_frozen")
    assert (await client.get("/v1/agents", headers=headers)).status_code == 200


async def test_suspended_tenant_keeps_member_access(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine, "suspended")
    editor = await sign_in(client, auth_engine, rw_engine, email=f"{unique('e')}@x.test", role="editor", tenant_id=tid)
    assert (await client.get("/v1/agents", headers=editor.headers(False))).status_code == 200
    assert (await client.post("/v1/agents", json={}, headers=editor.headers(True))).status_code == 422


async def test_disabled_user_and_expired_or_revoked_sessions_are_refused(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('v')}@x.test", role="viewer", tenant_id=tid)
    assert (await client.get("/v1/agents", headers=me.headers(False))).status_code == 200
    async with auth_engine.begin() as conn:
        await conn.execute(text("UPDATE app.users SET status = 'disabled' WHERE id = :u"), {"u": me.user_id})
    refused = await client.get("/v1/agents", headers=me.headers(False))
    assert (refused.status_code, refused.json()["code"]) == (401, "unauthenticated")
    other = await sign_in(client, auth_engine, rw_engine, email=f"{unique('v')}@x.test", role="viewer", tenant_id=tid)
    async with auth_engine.begin() as conn:
        await conn.execute(
            text("UPDATE app.user_sessions SET revoked_at = now() WHERE id = :s"), {"s": other.session_id}
        )
    assert (await client.get("/v1/agents", headers=other.headers(False))).status_code == 401
    garbage = {"Cookie": "kahiye_session=nope", "X-Kahiye-Tenant": str(tid)}
    assert (await client.get("/v1/agents", headers=garbage)).status_code == 401


async def test_a_dead_session_cookie_asks_to_sign_in_not_for_an_api_key(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('v')}@x.test", role="viewer", tenant_id=tid)
    async with auth_engine.begin() as conn:
        await conn.execute(
            text("UPDATE app.user_sessions SET idle_expires_at = :t WHERE id = :s"),
            {"t": NOW - timedelta(minutes=1), "s": me.session_id},
        )
    expected = {"code": "unauthenticated", "message": "sign in to continue"}
    for headers in (me.headers(False), {"Cookie": "kahiye_session=nope", "X-Kahiye-Tenant": str(tid)}):
        response = await client.get("/v1/agents", headers=headers)
        assert (response.status_code, response.json()) == (401, expected)
    write = await client.post("/v1/agents", json={}, headers=me.headers(True))
    assert (write.status_code, write.json()) == (401, expected)


async def test_current_user_dependency_is_401_without_a_session_and_checks_csrf(client, auth_engine, rw_engine):
    async def whoami(user: User) -> dict[str, str]:
        return {"email": user.email}

    async def act(user: User) -> dict[str, str]:
        return {"user": str(user.user_id)}

    client.app.add_api_route("/v1/whoami", whoami, methods=["GET"])
    client.app.add_api_route("/v1/act", act, methods=["POST"])
    anonymous = await client.get("/v1/whoami")
    assert (anonymous.status_code, anonymous.json()["code"]) == (401, "unauthenticated")
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('u')}@x.test", role=None, tenant_id=None)
    ok = await client.get("/v1/whoami", headers=me.headers(False))
    assert (ok.status_code, ok.json()["email"].endswith("@x.test")) == (200, True)
    assert (await client.post("/v1/act", headers=me.headers(False))).json()["code"] == "csrf_failed"
    assert (await client.post("/v1/act", headers=me.headers(True))).status_code == 200
    both = await client.post("/v1/act", headers=me.headers(True) | {"Authorization": "Bearer x"})
    assert both.json()["code"] == "ambiguous_credentials"


async def test_api_mount_is_hidden_from_openapi(client):
    paths = client.app.openapi()["paths"]
    assert "/v1/agents" in paths and "/v1/calls" in paths
    assert not [p for p in paths if p.startswith("/api/v1")]
    assert (await client.get("/api/v1/agents")).status_code == 401


async def test_existing_api_key_contracts_unchanged(rw_engine, client):
    tid = await tenant_id(rw_engine)
    other = await tenant_id(rw_engine)
    key = await create_api_key(rw_engine, tid, name="k", scopes=("config:write",), env="test")
    headers = {"Authorization": f"Bearer {key.token}"}
    assert (await client.get("/v1/agents", headers=headers)).status_code == 200
    matching = await client.get("/v1/agents", headers=headers | {"X-Kahiye-Tenant": str(tid)})
    assert matching.status_code == 200
    mismatch = await client.get("/v1/agents", headers=headers | {"X-Kahiye-Tenant": str(other)})
    assert (mismatch.status_code, mismatch.json()["code"]) == (403, "tenant_mismatch")
    calls_only = await create_api_key(rw_engine, tid, name="c", scopes=("calls:write",), env="test")
    refused = await client.post("/v1/agents", json={}, headers={"Authorization": f"Bearer {calls_only.token}"})
    assert (refused.status_code, refused.json()) == (
        403,
        {"code": "scope_missing", "message": "this API key lacks the config:write scope"},
    )
    unreadable = await client.get("/v1/agents", headers={"Authorization": f"Bearer {calls_only.token}"})
    assert unreadable.json()["message"] == "this API key lacks the config:write or read scope"
    reader = await create_api_key(rw_engine, tid, name="r", scopes=("read",), env="test")
    read_headers = {"Authorization": f"Bearer {reader.token}"}
    assert (await client.get("/v1/agents", headers=read_headers)).status_code == 200
    assert (await client.post("/v1/agents", json={}, headers=read_headers)).json()["code"] == "scope_missing"
    anonymous = await client.get("/v1/agents")
    assert anonymous.json() == {
        "code": "unauthenticated",
        "message": "a valid API key is required: Authorization: Bearer <key>",
    }


# --- auth routes (task 7) ---

LINK = re.compile(r"/(?:invite|reset)/([A-Za-z0-9_-]{43})")


def token_in(text_: str) -> str:
    found = LINK.search(text_)
    assert found
    return found.group(1)


def cookie_headers(response) -> dict[str, str]:
    return {h.split("=", 1)[0]: h for h in response.headers.get_list("set-cookie")}


def cookie_value(response, name: str) -> str:
    return cookie_headers(response)[name].split(";", 1)[0].split("=", 1)[1]


def sent_to(client, address: str) -> list[Any]:
    return [m for m in client.deps.email.sent if m.to == address]


async def member(client, auth_engine, rw_engine, pw_hash, *, email=None, role="editor", slug="acme", status="active"):
    email = email or f"{unique('u')}@x.test"
    tid = (await insert_tenant(rw_engine, slug=slug, status=status)).tenant_id
    uid = await insert_user(auth_engine, email=email, password_hash=pw_hash)
    await insert_membership(rw_engine, tid, uid, role)
    return email, uid, tid


async def login(client, email: str, password: str = TEST_PASSWORD, **kwargs):
    client.cookies.clear()  # each call is a fresh browser unless it passes its own Cookie header
    return await client.post("/v1/auth/login", json={"email": email, "password": password}, **kwargs)


async def test_login_sets_both_cookies_and_returns_memberships(client, auth_engine, rw_engine, pw_hash):
    email, uid, tid = await member(client, auth_engine, rw_engine, pw_hash)
    response = await login(client, f"  {email.upper()} ")
    assert response.status_code == 200, response.text
    cookies = cookie_headers(response)
    assert "HttpOnly" in cookies["kahiye_session"] and "Max-Age=604800" in cookies["kahiye_session"]
    assert "HttpOnly" not in cookies["kahiye_csrf"] and "Max-Age=604800" in cookies["kahiye_csrf"]
    body = response.json()
    assert (body["user"]["id"], body["user"]["email"], body["user"]["is_platform_admin"]) == (str(uid), email, False)
    assert body["memberships"] == [{"tenant_id": str(tid), "slug": "acme", "role": "editor", "status": "active"}]
    me = await client.get("/v1/me", headers={"Cookie": f"kahiye_session={cookie_value(response, 'kahiye_session')}"})
    assert me.json() == body


async def test_deployed_cookie_names_are_host_prefixed_and_secure(pg, rw_engine, auth_engine, jobs, pw_hash):
    base = make_api_deps(pg, rw_engine, auth_engine, jobs).settings
    deps = make_api_deps(pg, rw_engine, auth_engine, jobs, settings=base.model_copy(update={"env": "staging"}))
    async with api_client(deps) as staged:
        email, *_ = await member(staged, auth_engine, rw_engine, pw_hash)
        response = await login(staged, email)
    cookies = response.headers.get_list("set-cookie")
    assert any(c.startswith("__Host-kahiye_session=") and "Secure" in c and "HttpOnly" in c for c in cookies)
    assert any(c.startswith("__Host-kahiye_csrf=") and "Secure" in c for c in cookies)


async def test_me_and_switcher_expose_each_tenants_status(client, auth_engine, rw_engine, pw_hash):
    email, uid, _ = await member(client, auth_engine, rw_engine, pw_hash, slug="alpha", status="suspended")
    frozen = (await insert_tenant(rw_engine, slug="beta", status="frozen")).tenant_id
    await insert_membership(rw_engine, frozen, uid, "viewer")
    active = (await insert_tenant(rw_engine, slug="gamma")).tenant_id
    await insert_membership(rw_engine, active, uid, "admin")
    body = (await login(client, email)).json()
    assert [(m["slug"], m["role"], m["status"]) for m in body["memberships"]] == [
        ("alpha", "editor", "suspended"),
        ("beta", "viewer", "frozen"),
        ("gamma", "admin", "active"),
    ]


async def test_failed_logins_are_indistinguishable(client, auth_engine, rw_engine, pw_hash):
    email, *_ = await member(client, auth_engine, rw_engine, pw_hash)
    wrong = await login(client, email, "not the password 1")
    unknown = await login(client, "nobody@x.test")
    assert (wrong.status_code, wrong.json()) == (unknown.status_code, unknown.json())
    assert wrong.json() == {"code": "invalid_credentials", "message": "invalid email or password"}
    assert "set-cookie" not in wrong.headers


async def test_five_failures_lock_and_email_once_then_reset_unlocks(client, auth_engine, rw_engine, pw_hash):
    email, *_ = await member(client, auth_engine, rw_engine, pw_hash)
    for _ in range(5):
        assert (await login(client, email, "wrong password 12")).status_code == 401
    assert len(sent_to(client, email)) == 1 and "locked" in sent_to(client, email)[0].subject
    assert (await login(client, email)).status_code == 401
    assert (await login(client, email, "wrong password 12")).status_code == 401
    assert len(sent_to(client, email)) == 1
    assert (await client.post("/v1/auth/password-reset", json={"email": email})).status_code == 202
    (mail,) = [m for m in sent_to(client, email) if "Reset" in m.subject]
    token = token_in(mail.text)
    new = "a brand new passphrase 77"
    done = await client.post("/v1/auth/password-reset/confirm", json={"token": token, "new_password": new})
    assert done.status_code == 204
    assert [m.subject for m in sent_to(client, email)][-1] == "Your kahiye password was changed"
    assert (await login(client, email, new)).status_code == 200


async def test_login_ip_throttle_returns_429_with_retry_after(client):
    for _ in range(20):
        assert (await login(client, "nobody@x.test")).status_code == 401
    blocked = await login(client, "nobody@x.test")
    assert (blocked.status_code, blocked.json()["code"]) == (429, "rate_limited")
    assert blocked.headers["Retry-After"] == "900"
    async with client.deps.auth_db.connect() as conn:
        keys = (await conn.execute(text("SELECT bucket_key FROM app.auth_throttle"))).scalars().all()
    assert keys == [throttle.login_ip_key("127.0.0.1")]


async def test_reset_request_is_always_202(client, auth_engine, rw_engine, pw_hash):
    email, *_ = await member(client, auth_engine, rw_engine, pw_hash)
    invited = (await service.issue_invite(auth_engine, "invited@x.test", created_by=None, now=NOW)).user
    disabled = await insert_user(auth_engine, email="off@x.test", status="disabled", password_hash=pw_hash)
    responses = [
        await client.post("/v1/auth/password-reset", json={"email": address})
        for address in (email, "ghost@x.test", invited.email, "off@x.test", f" {email.upper()}", email, email)
    ]
    assert {(r.status_code, r.text) for r in responses} == {(202, responses[0].text)}
    assert disabled and len(sent_to(client, email)) == 3  # the fourth request for one email sends nothing
    for address in ("ghost@x.test", "invited@x.test", "off@x.test"):
        assert sent_to(client, address) == []
    assert "Retry-After" not in responses[-1].headers


async def test_reset_request_emails_in_background_not_inline(client, auth_engine, rw_engine, pw_hash):
    email, *_ = await member(client, auth_engine, rw_engine, pw_hash)
    events: list[str] = []
    real = client.deps.email.send

    def send(mail):
        events.append("email")
        real(mail)

    client.deps.email.send = send
    app = client.app
    body = f'{{"email": "{email}"}}'.encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/auth/password-reset",
        "raw_path": b"/v1/auth/password-reset",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8000),
    }
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def emit(message):
        if message["type"] == "http.response.body" and not message.get("more_body"):
            events.append("response")

    await app(scope, receive, emit)
    assert events == ["response", "email"]


async def test_reset_ip_throttle_is_the_only_429(client):
    for n in range(10):
        assert (await client.post("/v1/auth/password-reset", json={"email": f"a{n}@x.test"})).status_code == 202
    blocked = await client.post("/v1/auth/password-reset", json={"email": "z@x.test"})
    assert (blocked.status_code, blocked.json()["code"]) == (429, "rate_limited")
    assert int(blocked.headers["Retry-After"]) > 0


async def invite(auth_engine, email: str) -> str:
    issued = await service.issue_invite(auth_engine, email, created_by=None, now=NOW)
    assert issued.token
    return issued.token


async def test_accept_invite_activates_and_signs_in(client, auth_engine):
    token = await invite(auth_engine, "asha@x.test")
    response = await client.post(
        "/v1/auth/invitations/accept",
        json={"token": token, "password": "a brand new passphrase 77", "display_name": " Asha "},
    )
    assert response.status_code == 200, response.text
    assert (response.json()["user"]["email"], response.json()["user"]["display_name"]) == ("asha@x.test", "Asha")
    assert {"kahiye_session", "kahiye_csrf"} <= set(cookie_headers(response))
    assert (await login(client, "asha@x.test", "a brand new passphrase 77")).status_code == 200


async def test_accept_invite_revokes_the_session_it_replaces(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    old = await sign_in(client, auth_engine, rw_engine, email=f"{unique('v')}@x.test", role="viewer", tenant_id=tid)
    token = await invite(auth_engine, "asha@x.test")
    accepted = await client.post(
        "/v1/auth/invitations/accept",
        json={"token": token, "password": "a brand new passphrase 77", "display_name": "Asha"},
        headers=old.headers(True),
    )
    assert accepted.status_code == 200, accepted.text
    assert (await client.get("/v1/me", headers=old.headers(False))).status_code == 401
    fresh = {"Cookie": f"kahiye_session={cookie_value(accepted, 'kahiye_session')}"}
    assert (await client.get("/v1/me", headers=fresh)).json()["user"]["email"] == "asha@x.test"


async def test_accept_with_used_token_is_token_invalid(client, auth_engine):
    token = await invite(auth_engine, "asha@x.test")
    body = {"token": token, "password": "a brand new passphrase 77", "display_name": "Asha"}
    assert (await client.post("/v1/auth/invitations/accept", json=body)).status_code == 200
    again = await client.post("/v1/auth/invitations/accept", json=body)
    assert (again.status_code, again.json()["code"]) == (400, "token_invalid")
    junk = await client.post("/v1/auth/invitations/accept", json=body | {"token": "x" * 43})
    assert (junk.status_code, junk.json()["code"]) == (400, "token_invalid")
    empty = await client.post("/v1/auth/invitations/accept", json=body | {"display_name": ""})
    assert empty.status_code == 422


async def test_accept_refuses_a_whitespace_only_display_name(client, auth_engine):
    token = await invite(auth_engine, "blank@x.test")
    body = {"token": token, "password": "a brand new passphrase 77", "display_name": "  \t "}
    response = await client.post("/v1/auth/invitations/accept", json=body)
    assert (response.status_code, response.json()["errors"][0]["loc"]) == (422, ["body", "display_name"])
    ok = await client.post("/v1/auth/invitations/accept", json=body | {"display_name": "  Bela  "})
    assert (ok.status_code, ok.json()["user"]["display_name"]) == (200, "Bela")


async def test_weak_password_maps_to_the_field(client, auth_engine):
    token = await invite(auth_engine, "asha@x.test")
    response = await client.post(
        "/v1/auth/invitations/accept", json={"token": token, "password": "password1234", "display_name": "A"}
    )
    assert response.status_code == 422
    error = response.json()["errors"][0]
    assert (response.json()["code"], error["loc"], error["type"]) == (
        "password_rejected",
        ["body", "password"],
        "breached",
    )
    short = await client.post("/v1/auth/password-reset/confirm", json={"token": "x" * 43, "new_password": "abc"})
    assert short.json()["code"] == "token_invalid"
    email = f"{unique('w')}@x.test"
    uid = await insert_user(auth_engine, email=email)
    assert uid


async def test_reset_confirm_weak_password_maps_to_new_password(client, auth_engine, rw_engine, pw_hash):
    email, *_ = await member(client, auth_engine, rw_engine, pw_hash)
    await client.post("/v1/auth/password-reset", json={"email": email})
    token = token_in(sent_to(client, email)[0].text)
    response = await client.post("/v1/auth/password-reset/confirm", json={"token": token, "new_password": "short"})
    error = response.json()["errors"][0]
    assert (response.status_code, error["loc"], error["type"]) == (422, ["body", "new_password"], "too_short")


async def test_logout_revokes_and_clears(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('v')}@x.test", role="viewer", tenant_id=tid)
    out = await client.post("/v1/auth/logout", headers=me.headers(True))
    assert out.status_code == 204
    cleared = cookie_headers(out)
    assert 'kahiye_session=""' in cleared["kahiye_session"] and "Max-Age=0" in cleared["kahiye_session"]
    assert "Max-Age=0" in cleared["kahiye_csrf"]
    assert (await client.get("/v1/me", headers=me.headers(False))).status_code == 401


async def test_sessions_list_marks_current_and_delete_revokes_other(client, auth_engine, rw_engine):
    tid = await tenant_id(rw_engine)
    email = f"{unique('v')}@x.test"
    first = await sign_in(client, auth_engine, rw_engine, email=email, role="viewer", tenant_id=tid)
    async with auth_engine.begin() as conn:
        other = await create_session(
            conn, first.user_id, ip="10.0.0.9", user_agent="other", now=NOW + timedelta(minutes=1)
        )
    listed = await client.get("/v1/auth/sessions", headers=first.headers(False))
    rows = listed.json()
    assert [(r["id"], r["current"]) for r in rows] == [(str(other.id), False), (str(first.session_id), True)]
    assert {"created_at", "last_seen_at", "ip", "user_agent"} <= set(rows[0])
    assert (await client.delete(f"/v1/auth/sessions/{ID}", headers=first.headers(True))).status_code == 404
    gone = await client.delete(f"/v1/auth/sessions/{other.id}", headers=first.headers(True))
    assert gone.status_code == 204
    assert [r["id"] for r in (await client.get("/v1/auth/sessions", headers=first.headers(False))).json()] == [
        str(first.session_id)
    ]
    assert (await client.delete(f"/v1/auth/sessions/{other.id}", headers=first.headers(True))).status_code == 404


async def test_password_change_revokes_others_and_reports_wrong_current(client, auth_engine, rw_engine, pw_hash):
    email, uid, tid = await member(client, auth_engine, rw_engine, pw_hash)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('o')}@x.test", role="viewer", tenant_id=tid)
    first = await login(client, email)
    headers = {
        "Cookie": f"kahiye_session={cookie_value(first, 'kahiye_session')}",
        "X-Kahiye-CSRF": cookie_value(first, "kahiye_csrf"),
    }
    second = await login(client, email)
    wrong = await client.post(
        "/v1/auth/password", json={"current_password": "nope nope nope 1", "new_password": "x" * 14}, headers=headers
    )
    assert (wrong.status_code, wrong.json()["code"]) == (403, "current_password_wrong")
    weak = await client.post(
        "/v1/auth/password", json={"current_password": TEST_PASSWORD, "new_password": "short"}, headers=headers
    )
    assert (weak.status_code, weak.json()["errors"][0]["loc"]) == (422, ["body", "new_password"])
    new = "another fine passphrase 88"
    ok = await client.post(
        "/v1/auth/password", json={"current_password": TEST_PASSWORD, "new_password": new}, headers=headers
    )
    assert ok.status_code == 204
    assert (await client.get("/v1/me", headers=headers)).status_code == 200
    old = {"Cookie": f"kahiye_session={cookie_value(second, 'kahiye_session')}"}
    assert (await client.get("/v1/me", headers=old)).status_code == 401
    assert sent_to(client, email)[-1].subject == "Your kahiye password was changed"
    assert me


async def test_auth_endpoints_refuse_foreign_origin(client):
    foreign = {"Origin": "http://localhost:4000"}
    calls = (
        ("/v1/auth/login", {"email": "a@x.test", "password": "x"}),
        ("/v1/auth/password-reset", {"email": "a@x.test"}),
        ("/v1/auth/password-reset/confirm", {"token": "t", "new_password": "x"}),
        ("/v1/auth/invitations/accept", {"token": "t", "password": "x", "display_name": "A"}),
    )
    for path, body in calls:
        response = await client.post(path, json=body, headers=foreign)
        assert (response.status_code, response.json()["code"]) == (403, "origin_refused"), path
    own = await client.post(
        "/v1/auth/login", json={"email": "a@x.test", "password": "x"}, headers={"Origin": APP_ORIGIN}
    )
    assert own.status_code == 401


async def test_api_auth_mount_is_hidden_and_documented(client):
    paths = client.app.openapi()["paths"]
    assert {"/v1/auth/login", "/v1/me", "/v1/auth/sessions", "/v1/auth/invitations/accept"} <= set(paths)
    assert (await client.post("/api/v1/auth/login", json={"email": "a@x.test", "password": "x"})).status_code == 401


async def test_purge_loop_runs_at_start_and_repeats_until_cancelled(client, auth_engine):
    token = await invite(auth_engine, "old@x.test")
    async with auth_engine.begin() as conn:
        await conn.execute(text("UPDATE app.auth_tokens SET expires_at = :t"), {"t": NOW - timedelta(days=60)})
    task = asyncio.create_task(purge_loop(client.deps, interval_s=0.05))
    for _ in range(100):
        async with auth_engine.connect() as conn:
            if (await conn.execute(text("SELECT count(*) FROM app.auth_tokens"))).scalar() == 0:
                break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError("purge never ran")
    assert token
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_lifespan_runs_the_purge_and_shuts_down_cleanly(pg, rw_engine, auth_engine):
    token = await invite(auth_engine, "old@x.test")
    async with auth_engine.begin() as conn:
        await conn.execute(text("UPDATE app.auth_tokens SET expires_at = now() - interval '60 days'"))
    settings = make_api_deps(pg, rw_engine, auth_engine, None).settings  # type: ignore[arg-type]
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        for _ in range(100):
            async with auth_engine.connect() as conn:
                if (await conn.execute(text("SELECT count(*) FROM app.auth_tokens"))).scalar() == 0:
                    break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("the lifespan never purged")
    assert token


LONG_EMAIL = "a" * 314 + "@x.test"
LONG_PASSWORD = "p" * 1025


def refused_field(response) -> list[list[str]]:
    assert (response.status_code, response.json()["code"]) == (422, "validation_failed"), response.text
    return [e["loc"] for e in response.json()["errors"]]


async def test_auth_bodies_cap_email_and_password_lengths(client, auth_engine, rw_engine):
    calls = (
        ("/v1/auth/login", {"email": LONG_EMAIL, "password": "x"}, "email"),
        ("/v1/auth/login", {"email": "a@x.test", "password": LONG_PASSWORD}, "password"),
        ("/v1/auth/password-reset", {"email": LONG_EMAIL}, "email"),
        ("/v1/auth/password-reset/confirm", {"token": "t", "new_password": LONG_PASSWORD}, "new_password"),
        ("/v1/auth/invitations/accept", {"token": "t", "password": LONG_PASSWORD, "display_name": "A"}, "password"),
    )
    for path, body, field in calls:
        assert ["body", field] in refused_field(await client.post(path, json=body)), path
    at_limit = await client.post("/v1/auth/login", json={"email": LONG_EMAIL[1:], "password": "p" * 1024})
    assert at_limit.status_code == 401
    tid = await tenant_id(rw_engine)
    me = await sign_in(client, auth_engine, rw_engine, email=f"{unique('v')}@x.test", role="viewer", tenant_id=tid)
    for field in ("current_password", "new_password"):
        body = {"current_password": "x", "new_password": "y"} | {field: LONG_PASSWORD}
        response = await client.post("/v1/auth/password", json=body, headers=me.headers(True))
        assert ["body", field] in refused_field(response)


async def test_login_over_an_existing_session_revokes_it(client, auth_engine, rw_engine, pw_hash):
    email, *_ = await member(client, auth_engine, rw_engine, pw_hash)
    first = await login(client, email)
    old = {"Cookie": f"kahiye_session={cookie_value(first, 'kahiye_session')}"}
    second = await login(client, email, headers=old)
    assert second.status_code == 200
    assert (await client.get("/v1/me", headers=old)).status_code == 401
    new = {"Cookie": f"kahiye_session={cookie_value(second, 'kahiye_session')}"}
    assert (await client.get("/v1/me", headers=new)).status_code == 200
    failed = await login(client, email, "wrong password 12", headers=new)
    assert failed.status_code == 401
    assert (await client.get("/v1/me", headers=new)).status_code == 200


async def test_failing_email_sender_never_escapes_the_background_task(
    client, auth_engine, rw_engine, pw_hash, monkeypatch
):
    email, *_ = await member(client, auth_engine, rw_engine, pw_hash)

    async def boom(backend, mail) -> bool:
        raise RuntimeError("sender exploded")

    monkeypatch.setattr("kahiye.api.auth_routes.deliver", boom)
    with capture_logs() as logs:
        first = await login(client, email)
        headers = {
            "Cookie": f"kahiye_session={cookie_value(first, 'kahiye_session')}",
            "X-Kahiye-CSRF": cookie_value(first, "kahiye_csrf"),
        }
        new = "another fine passphrase 88"
        changed = await client.post(
            "/v1/auth/password", json={"current_password": TEST_PASSWORD, "new_password": new}, headers=headers
        )
        assert changed.status_code == 204
        assert (await client.post("/v1/auth/password-reset", json={"email": email})).status_code == 202
        for _ in range(5):
            assert (await login(client, email, "wrong password 12")).status_code == 401
    failures = [log for log in logs if log["event"] == "auth_email_failed"]
    assert sorted(log["kind"] for log in failures) == ["lockout", "password_changed", "password_reset"]
    assert email not in str(logs)
