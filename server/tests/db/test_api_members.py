import asyncio
from collections.abc import AsyncIterator

import procrastinate
import pytest
from api_harness import ApiClient, api_client, make_api_deps, sign_in, unique
from factories import insert_tenant, insert_user
from sqlalchemy import select, text

from kahiye.auth.passwords import hash_password
from kahiye.core.db import tenant_tx
from kahiye.core.models.tenancy import ApiKey, AuditLog, Membership
from kahiye.jobs import app as jobs_app

LINK = "http://localhost:3000/invite/"


class FailingEmail:
    def send(self, email) -> None:
        raise RuntimeError("smtp down")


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


async def tenant(rw_engine):
    return (await insert_tenant(rw_engine, slug=unique("t"))).tenant_id


async def who(client, auth_engine, rw_engine, tid, role):
    return await sign_in(client, auth_engine, rw_engine, email=f"{unique(role)}@x.test", role=role, tenant_id=tid)


async def audit(rw_engine, tid, action):
    async with tenant_tx(rw_engine, tid) as conn:
        return list((await conn.execute(select(AuditLog).where(AuditLog.action == action))).all())


async def tokens(auth_engine, email):
    async with auth_engine.connect() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT t.id FROM app.auth_tokens t JOIN app.users u ON u.id = t.user_id "
                    "WHERE u.email = :e AND t.kind = 'invite' AND t.consumed_at IS NULL"
                ),
                {"e": email},
            )
        ).all()


async def test_owner_invites_editor_and_email_carries_the_link(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    owner = await who(client, auth_engine, rw_engine, tid, "owner")
    email = f"{unique('new')}@x.test"
    response = await client.post(
        "/v1/members", json={"email": email.upper(), "role": "editor"}, headers=owner.headers(True)
    )
    body = response.json()
    assert (response.status_code, body["email_sent"], body["member"]["email"], body["member"]["role"]) == (
        201,
        True,
        email,
        "editor",
    )
    assert body["member"]["status"] == "invited"
    [sent] = client.deps.email.sent
    assert (sent.to, LINK in sent.text) == (email, True)
    assert len(await tokens(auth_engine, email)) == 1
    listed = await client.get("/v1/members", headers=owner.headers(False))
    assert {m["email"] for m in listed.json()} == {email, owner_email(listed, owner)}


def owner_email(listed, owner):
    return next(m["email"] for m in listed.json() if m["user_id"] == str(owner.user_id))


async def test_resend_returns_200_and_replaces_token(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    owner = await who(client, auth_engine, rw_engine, tid, "owner")
    email = f"{unique('new')}@x.test"
    body = {"email": email, "role": "viewer"}
    assert (await client.post("/v1/members", json=body, headers=owner.headers(True))).status_code == 201
    [first] = await tokens(auth_engine, email)
    again = await client.post("/v1/members", json=body | {"email": email.upper()}, headers=owner.headers(True))
    assert (again.status_code, again.json()["member"]["role"]) == (200, "viewer")
    [second] = await tokens(auth_engine, email)
    assert first.id != second.id
    assert len(client.deps.email.sent) == 2


async def test_reinvite_with_another_role_keeps_the_role_and_is_409(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    owner = await who(client, auth_engine, rw_engine, tid, "owner")
    email = f"{unique('new')}@x.test"
    assert (
        await client.post("/v1/members", json={"email": email, "role": "viewer"}, headers=owner.headers(True))
    ).status_code == 201
    [token] = await tokens(auth_engine, email)
    other = await client.post("/v1/members", json={"email": email, "role": "analyst"}, headers=owner.headers(True))
    body = other.json()
    assert (other.status_code, body["code"]) == (409, "already_member")
    assert body["errors"] == [
        {
            "loc": ["body", "email"],
            "msg": "this person is already a member with the viewer role",
            "type": "already_member",
            "ctx": {"role": "viewer"},
        }
    ]
    assert await tokens(auth_engine, email) == [token]
    assert len(client.deps.email.sent) == 1
    async with tenant_tx(rw_engine, tid) as conn:
        assert await conn.scalar(select(Membership.role).where(Membership.user_id != owner.user_id)) == "viewer"


async def test_inviting_an_active_user_adds_membership_and_notifies(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    owner = await who(client, auth_engine, rw_engine, tid, "owner")
    email = f"{unique('act')}@x.test"
    await insert_user(auth_engine, email=email, password_hash=await hash_password("correct horse battery 42"))
    response = await client.post("/v1/members", json={"email": email, "role": "admin"}, headers=owner.headers(True))
    assert (response.status_code, response.json()["member"]["status"]) == (201, "active")
    [sent] = client.deps.email.sent
    assert sent.subject.startswith("You were added") and LINK not in sent.text
    assert await tokens(auth_engine, email) == []
    dup = await client.post("/v1/members", json={"email": email, "role": "admin"}, headers=owner.headers(True))
    assert (dup.status_code, dup.json()["code"]) == (409, "already_member")
    assert dup.json()["errors"][0]["ctx"] == {"role": "admin"}


async def test_admin_cannot_invite_owner(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    admin = await who(client, auth_engine, rw_engine, tid, "admin")
    email = f"{unique('o')}@x.test"
    response = await client.post("/v1/members", json={"email": email, "role": "owner"}, headers=admin.headers(True))
    assert (response.status_code, response.json()["code"]) == (403, "role_insufficient")
    owner = await who(client, auth_engine, rw_engine, tid, "owner")
    target = await who(client, auth_engine, rw_engine, tid, "editor")
    promote = await client.patch(f"/v1/members/{target.user_id}", json={"role": "owner"}, headers=admin.headers(True))
    assert (promote.status_code, promote.json()["code"]) == (403, "role_insufficient")
    demote = await client.patch(f"/v1/members/{owner.user_id}", json={"role": "viewer"}, headers=admin.headers(True))
    assert demote.status_code == 403
    gone = await client.delete(f"/v1/members/{owner.user_id}", headers=admin.headers(True))
    assert gone.status_code == 403
    editor = await who(client, auth_engine, rw_engine, tid, "editor")
    assert (await client.get("/v1/members", headers=editor.headers(False))).status_code == 403


async def test_only_an_owner_changes_or_removes_members(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    admin = await who(client, auth_engine, rw_engine, tid, "admin")
    owner = await who(client, auth_engine, rw_engine, tid, "owner")
    target = await who(client, auth_engine, rw_engine, tid, "editor")
    patch = await client.patch(f"/v1/members/{target.user_id}", json={"role": "viewer"}, headers=admin.headers(True))
    assert (patch.status_code, patch.json()["code"]) == (403, "role_insufficient")
    gone = await client.delete(f"/v1/members/{target.user_id}", headers=admin.headers(True))
    assert (gone.status_code, gone.json()["code"]) == (403, "role_insufficient")
    ok = await client.patch(f"/v1/members/{target.user_id}", json={"role": "viewer"}, headers=owner.headers(True))
    assert (ok.status_code, ok.json()["role"]) == (200, "viewer")
    assert (await client.delete(f"/v1/members/{target.user_id}", headers=owner.headers(True))).status_code == 204


async def test_last_owner_cannot_be_removed_or_demoted(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    owner = await who(client, auth_engine, rw_engine, tid, "owner")
    demote = await client.patch(f"/v1/members/{owner.user_id}", json={"role": "admin"}, headers=owner.headers(True))
    assert (demote.status_code, demote.json()["code"]) == (409, "last_owner")
    gone = await client.delete(f"/v1/members/{owner.user_id}", headers=owner.headers(True))
    assert (gone.status_code, gone.json()["code"]) == (409, "last_owner")
    second = await who(client, auth_engine, rw_engine, tid, "owner")
    assert (await client.delete(f"/v1/members/{owner.user_id}", headers=second.headers(True))).status_code == 204
    again = await client.delete(f"/v1/members/{second.user_id}", headers=second.headers(True))
    assert again.status_code == 409
    missing = await client.delete(f"/v1/members/{owner.user_id}", headers=second.headers(True))
    assert (missing.status_code, missing.json()["code"]) == (404, "not_found")


async def test_member_changes_are_audited(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    owner = await who(client, auth_engine, rw_engine, tid, "owner")
    email = f"{unique('n')}@x.test"
    created = await client.post("/v1/members", json={"email": email, "role": "viewer"}, headers=owner.headers(True))
    uid = created.json()["member"]["user_id"]
    await client.patch(f"/v1/members/{uid}", json={"role": "editor"}, headers=owner.headers(True))
    await client.delete(f"/v1/members/{uid}", headers=owner.headers(True))
    [invited] = await audit(rw_engine, tid, "member.invited")
    [changed] = await audit(rw_engine, tid, "member.role_changed")
    [removed] = await audit(rw_engine, tid, "member.removed")
    assert (invited.actor_kind, invited.actor_id, invited.resource_id, invited.after["role"]) == (
        "user",
        owner.user_id,
        uid,
        "viewer",
    )
    assert (changed.before["role"], changed.after["role"]) == ("viewer", "editor")
    assert removed.before["role"] == "editor"
    assert "email" not in str(invited.after)


async def test_email_failure_still_creates_the_invitation(pg, rw_engine, auth_engine, jobs):
    deps = make_api_deps(pg, rw_engine, auth_engine, jobs, email=FailingEmail())
    async with api_client(deps) as client:
        tid = await tenant(rw_engine)
        owner = await who(client, auth_engine, rw_engine, tid, "owner")
        email = f"{unique('n')}@x.test"
        response = await client.post(
            "/v1/members", json={"email": email, "role": "viewer"}, headers=owner.headers(True)
        )
        assert (response.status_code, response.json()["email_sent"]) == (201, False)
        assert len(await tokens(auth_engine, email)) == 1


async def test_a_tenant_lists_only_its_own_members(client, auth_engine, rw_engine):
    one, two = await tenant(rw_engine), await tenant(rw_engine)
    a = await who(client, auth_engine, rw_engine, one, "owner")
    b = await who(client, auth_engine, rw_engine, two, "owner")
    mine = await client.get("/v1/members", headers=a.headers(False))
    theirs = await client.get("/v1/members", headers=b.headers(False))
    assert [m["user_id"] for m in mine.json()] == [str(a.user_id)]
    assert [m["user_id"] for m in theirs.json()] == [str(b.user_id)]
    cross = await client.patch(f"/v1/members/{b.user_id}", json={"role": "viewer"}, headers=a.headers(True))
    assert (cross.status_code, cross.json()["code"]) == (404, "not_found")
    async with tenant_tx(rw_engine, two) as conn:
        assert (await conn.scalar(select(Membership.role).where(Membership.user_id == b.user_id))) == "owner"


async def test_frozen_tenant_refuses_invites(client, auth_engine, rw_engine):
    tid = (await insert_tenant(rw_engine, slug=unique("f"), status="frozen")).tenant_id
    owner = await who(client, auth_engine, rw_engine, tid, "owner")
    response = await client.post(
        "/v1/members", json={"email": "a@x.test", "role": "viewer"}, headers=owner.headers(True)
    )
    assert (response.status_code, response.json()["code"]) == (403, "tenant_frozen")
    assert (await client.get("/v1/members", headers=owner.headers(False))).status_code == 200


async def test_api_key_secret_shown_once_and_revoke_audited(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    admin = await who(client, auth_engine, rw_engine, tid, "admin")
    created = await client.post(
        "/v1/api-keys", json={"name": "ci", "scopes": ["read", "calls:write"]}, headers=admin.headers(True)
    )
    body = created.json()
    assert created.status_code == 201
    secret, view = body["secret"], body["key"]
    assert secret.startswith("kh_test_") and view["prefix"] in secret and "secret" not in view
    assert (view["name"], view["scopes"], view["revoked_at"]) == ("ci", ["read", "calls:write"], None)
    listed = await client.get("/v1/api-keys", headers=admin.headers(False))
    assert secret.split("_", 3)[-1] not in listed.text and [k["id"] for k in listed.json()] == [view["id"]]
    async with tenant_tx(rw_engine, tid) as conn:
        row = (await conn.execute(select(ApiKey))).one()
    assert row.created_by == admin.user_id and secret.encode() not in bytes(row.secret_hash)
    bad = await client.post("/v1/api-keys", json={"name": "x", "scopes": ["root"]}, headers=admin.headers(True))
    assert (bad.status_code, bad.json()["code"]) == (422, "validation_failed")
    editor = await who(client, auth_engine, rw_engine, tid, "editor")
    refused = await client.get("/v1/api-keys", headers=editor.headers(False))
    assert (refused.status_code, refused.json()["code"]) == (403, "role_insufficient")
    assert (await client.delete(f"/v1/api-keys/{view['id']}", headers=admin.headers(True))).status_code == 204
    [made] = await audit(rw_engine, tid, "api_key.created")
    [revoked] = await audit(rw_engine, tid, "api_key.revoked")
    assert (made.actor_id, revoked.actor_id, revoked.resource_id) == (admin.user_id, admin.user_id, view["id"])
    after = await client.get("/v1/api-keys", headers=admin.headers(False))
    assert after.json()[0]["revoked_at"] is not None
    unknown = await client.delete(f"/v1/api-keys/{admin.user_id}", headers=admin.headers(True))
    assert unknown.status_code == 404
    using = await client.get("/v1/agents", headers={"Authorization": f"Bearer {secret}"})
    assert using.status_code == 401


async def test_api_key_create_is_not_cacheable_and_key_works_until_revoked(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    admin = await who(client, auth_engine, rw_engine, tid, "admin")
    created = await client.post("/v1/api-keys", json={"name": "ci", "scopes": ["read"]}, headers=admin.headers(True))
    assert created.headers["cache-control"] == "no-store"
    bearer = {"Authorization": f"Bearer {created.json()['secret']}"}
    assert (await client.get("/v1/agents", headers=bearer)).status_code == 200
    members = await client.get("/v1/members", headers=bearer)
    assert (members.status_code, members.json()["code"]) == (403, "scope_missing")
    platform = await client.get("/v1/platform/tenants", headers=bearer)
    assert (platform.status_code, platform.json()["code"]) == (401, "unauthenticated")
    await client.delete(f"/v1/api-keys/{created.json()['key']['id']}", headers=admin.headers(True))
    assert (await client.get("/v1/agents", headers=bearer)).status_code == 401


async def test_invited_only_owners_do_not_count_as_the_last_owner(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    owner = await who(client, auth_engine, rw_engine, tid, "owner")
    invited = await client.post(
        "/v1/members", json={"email": f"{unique('o')}@x.test", "role": "owner"}, headers=owner.headers(True)
    )
    assert invited.status_code == 201
    gone = await client.delete(f"/v1/members/{owner.user_id}", headers=owner.headers(True))
    assert (gone.status_code, gone.json()["code"]) == (409, "last_owner")
    demote = await client.patch(f"/v1/members/{owner.user_id}", json={"role": "admin"}, headers=owner.headers(True))
    assert demote.status_code == 409
    pending = invited.json()["member"]["user_id"]
    assert (await client.delete(f"/v1/members/{pending}", headers=owner.headers(True))).status_code == 204


async def test_concurrent_double_invite_never_500s(client, auth_engine, rw_engine):
    tid = await tenant(rw_engine)
    owner = await who(client, auth_engine, rw_engine, tid, "owner")
    body = {"email": f"{unique('d')}@x.test", "role": "viewer"}
    first, second = await asyncio.gather(
        *(client.post("/v1/members", json=body, headers=owner.headers(True)) for _ in range(2))
    )
    assert sorted((first.status_code, second.status_code)) in ([200, 201], [201, 201])
