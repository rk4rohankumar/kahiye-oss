from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import procrastinate
import pytest
from api_harness import ApiClient, Browser, api_client, make_api_deps, sign_in, unique
from factories import insert_tenant
from sqlalchemy import insert, select, update
from sqlalchemy.exc import DataError

from kahiye.api import contacts as contacts_api
from kahiye.api.permissions import Role
from kahiye.callee.csv_import import MAX_BYTES
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import RoutingRuleRow
from kahiye.core.models.runtime import Contact
from kahiye.core.models.tenancy import AuditLog, Tenant
from kahiye.jobs import app as jobs_app
from kahiye.tenants.api_keys import create_api_key

PHONE = "+919000000031"
OTHER = "+919000000032"
PLAN = {"key": "plan", "type": "enum", "enum_values": ["basic", "plus"], "label": "Plan"}
VISITS = {"key": "visits", "type": "number", "label": "Visits"}


@dataclass
class World:
    client: ApiClient
    tenant_id: UUID
    agent_id: UUID
    rw_engine: object
    auth_engine: object

    async def session(self, role: Role) -> dict[str, str]:
        who: Browser = await sign_in(
            self.client,
            self.auth_engine,  # type: ignore[arg-type]
            self.rw_engine,  # type: ignore[arg-type]
            email=f"{unique(role)}@x.test",
            role=role,
            tenant_id=self.tenant_id,
        )
        return who.headers(True)

    async def key(self, *scopes: str) -> dict[str, str]:
        made = await create_api_key(self.rw_engine, self.tenant_id, name="test", scopes=scopes, env="test")  # type: ignore[arg-type]
        return {"Authorization": f"Bearer {made.token}"}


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
    async with api_client(make_api_deps(pg, rw_engine, auth_engine, jobs)) as client:
        rows = await insert_tenant(rw_engine, slug=unique("t"))
        await set_gate(rw_engine, rows.tenant_id, gate)
        yield World(client, rows.tenant_id, rows.agent_id, rw_engine, auth_engine)


@pytest.fixture
async def world(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[World]:
    async for made in make_world(pg, rw_engine, auth_engine, jobs, gate=True):
        yield made


@pytest.fixture
async def gated(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[World]:
    async for made in make_world(pg, rw_engine, auth_engine, jobs, gate=False):
        yield made


async def audit_rows(rw_engine, tenant_id: UUID, action: str) -> list[Any]:
    async with tenant_tx(rw_engine, tenant_id) as conn:
        found = await conn.execute(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))
        return list(found.all())


async def contact_count(rw_engine, tenant_id: UUID) -> int:
    async with tenant_tx(rw_engine, tenant_id) as conn:
        return len((await conn.execute(select(Contact.id))).all())


def csv_file(text: str) -> dict[str, tuple[str, bytes, str]]:
    return {"file": ("contacts.csv", text.encode(), "text/csv")}


async def test_gate_off_refuses_every_contact_route(gated):
    editor = await gated.session("editor")
    contact_id = new_id()
    calls = [
        gated.client.get("/v1/contact-attributes", headers=editor),
        gated.client.put("/v1/contact-attributes", json=[PLAN], headers=editor),
        gated.client.get("/v1/contacts", headers=editor),
        gated.client.get(f"/v1/contacts/{contact_id}", headers=editor),
        gated.client.put("/v1/contacts/c-1", json={"phone": PHONE}, headers=editor),
        gated.client.post("/v1/contacts:bulkUpsert", json={"contacts": [{"phone": PHONE}]}, headers=editor),
        gated.client.post("/v1/contacts/import", files=csv_file(f"phone\n{PHONE}\n"), headers=editor),
    ]
    for call in calls:
        response = await call
        body = response.json()
        assert (response.status_code, body["code"]) == (403, "personal_data_disabled"), response.request.url
        assert body["message"] == (
            "Contacts and lookups are off for this workspace until its data agreement is signed. "
            "A platform admin turns them on."
        )
    key = await gated.key("contacts:write")
    for keyed in (
        await gated.client.get("/v1/contacts", headers=key),
        await gated.client.put("/v1/contacts/c-1", json={"phone": PHONE}, headers=key),
    ):
        assert (keyed.status_code, keyed.json()["code"]) == (403, "personal_data_disabled")
    assert await contact_count(gated.rw_engine, gated.tenant_id) == 0


async def platform_admin(world: World) -> dict[str, str]:
    who = await sign_in(
        world.client,
        world.auth_engine,  # type: ignore[arg-type]
        world.rw_engine,  # type: ignore[arg-type]
        email=f"{unique('ops')}@x.test",
        role=None,
        tenant_id=world.tenant_id,
        platform_admin=True,
    )
    return who.headers(True)


async def test_platform_admin_passes_the_role_check_but_not_the_gate(gated, world):
    refused = await gated.client.get("/v1/contacts", headers=await platform_admin(gated))
    assert (refused.status_code, refused.json()["code"]) == (403, "personal_data_disabled")
    allowed = await world.client.get("/v1/contacts", headers=await platform_admin(world))
    assert allowed.status_code == 200
    [listed] = await audit_rows(world.rw_engine, world.tenant_id, "contacts.listed")
    assert listed.actor_kind == "platform_admin"


async def test_another_tenant_cannot_see_contacts(world, pg, rw_engine, auth_engine, jobs):
    key = await world.key("contacts:write")
    created = (await world.client.put("/v1/contacts/c-1", json={"phone": PHONE}, headers=key)).json()
    async for other in make_world(pg, rw_engine, auth_engine, jobs, gate=True):
        editor = await other.session("editor")
        missing = await other.client.get(f"/v1/contacts/{created['id']}", headers=editor)
        assert (missing.status_code, missing.json()["code"]) == (404, "not_found")
        listed = await other.client.get("/v1/contacts", params={"phone": PHONE}, headers=editor)
        assert listed.json() == {"items": [], "next_cursor": None}


async def test_oversized_import_is_refused_before_auth(world):
    limit = MAX_BYTES + 64 * 1024
    declared = await world.client.post(
        "/v1/contacts/import", content=b"x" * (limit + 1), headers={"Content-Type": "multipart/form-data; boundary=b"}
    )
    assert (declared.status_code, declared.json()["code"]) == (413, "file_too_large")
    assert declared.headers["x-kahiye-request-id"].startswith("req_")

    async def chunks():
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="big.csv"\r\n\r\nphone\n'
        for _ in range(limit // (1024 * 1024) + 2):
            yield b"x" * (1024 * 1024)

    streamed = await world.client.post(
        "/api/v1/contacts/import", content=chunks(), headers={"Content-Type": "multipart/form-data; boundary=b"}
    )
    assert (streamed.status_code, streamed.json()["code"]) == (413, "file_too_large")
    assert streamed.headers["x-kahiye-request-id"].startswith("req_")
    unauthenticated = await world.client.post("/v1/contacts/import", files=csv_file(f"phone\n{PHONE}\n"))
    assert unauthenticated.status_code == 401


async def test_external_id_path_over_255_is_422(world):
    key = await world.key("contacts:write")
    response = await world.client.put(f"/v1/contacts/{'x' * 256}", json={"phone": PHONE}, headers=key)
    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["path", "external_id"]


async def test_put_contact_with_an_ill_typed_declared_attribute_is_422(world):
    editor = await world.session("editor")
    assert (await world.client.put("/v1/contact-attributes", json=[PLAN, VISITS], headers=editor)).status_code == 200
    body = {"phone": PHONE, "attributes": {"plan": "gold", "visits": 3, "shoe": 9}}
    response = await world.client.put("/v1/contacts/c-1", json=body, headers=editor)
    assert (response.status_code, response.json()["code"]) == (422, "attribute_type")
    assert response.json()["errors"][0]["loc"] == ["body", "attributes", "plan"]
    assert await contact_count(world.rw_engine, world.tenant_id) == 0
    body["attributes"]["plan"] = "plus"
    ok = await world.client.put("/v1/contacts/c-1", json=body, headers=editor)
    assert ok.status_code == 201 and ok.json()["attributes"] == {"plan": "plus", "visits": 3}


async def test_viewer_cannot_read_contacts_analyst_can(world):
    viewer, analyst = await world.session("viewer"), await world.session("analyst")
    refused = await world.client.get("/v1/contacts", headers=viewer)
    assert (refused.status_code, refused.json()["code"]) == (403, "role_insufficient")
    assert (await world.client.get("/v1/contacts", headers=analyst)).status_code == 200
    write = await world.client.put("/v1/contacts/c-1", json={"phone": PHONE}, headers=analyst)
    assert (write.status_code, write.json()["code"]) == (403, "role_insufficient")


async def test_import_reports_row_errors_and_counts(world):
    editor = await world.session("editor")
    assert (await world.client.put("/v1/contact-attributes", json=[PLAN], headers=editor)).status_code == 200
    text = f"phone,external_id,plan,shoe_size\nabc,c-1,basic,9\n{PHONE},c-2,plus,10\n{OTHER},c-3,gold,11\n"
    response = await world.client.post("/v1/contacts/import", files=csv_file(text), headers=editor)
    assert response.status_code == 200, response.text
    report = response.json()
    assert (report["inserted"], report["rejected"]) == (2, 1)
    assert report["issues"][0] == {
        "row": 2,
        "code": "phone_invalid",
        "message": "Not a phone number: use 10 digits or +91 followed by 10 digits.",
        "field": "phone",
    }
    assert [(i["row"], i["code"], i["field"]) for i in report["issues"][1:]] == [(4, "attribute_dropped", "plan")]
    assert report["ignored_columns"] == ["shoe_size"]
    [audit] = await audit_rows(world.rw_engine, world.tenant_id, "contacts.imported")
    assert audit.after == {"inserted": 2, "updated": 0, "adopted": 0, "merged": 0, "rejected": 1}


async def test_import_without_phone_header_is_422_csv_invalid(world):
    editor = await world.session("editor")
    response = await world.client.post("/v1/contacts/import", files=csv_file("name\nAsha\n"), headers=editor)
    assert (response.status_code, response.json()["code"]) == (422, "csv_invalid")


async def test_import_over_ten_megabytes_is_413(world):
    editor = await world.session("editor")
    big = b"phone\n" + b"9" * (10 * 1024 * 1024)
    response = await world.client.post(
        "/v1/contacts/import", files={"file": ("big.csv", big, "text/csv")}, headers=editor
    )
    assert (response.status_code, response.json()["code"]) == (413, "file_too_large")
    assert await contact_count(world.rw_engine, world.tenant_id) == 0


async def test_put_contact_inserts_then_updates(world):
    key = await world.key("contacts:write")
    first = await world.client.put("/v1/contacts/c-1", json={"phone": "9000000031", "name": "Asha"}, headers=key)
    assert first.status_code == 201, first.text
    view = first.json()
    assert (view["phone_e164"], view["external_id"], view["name"], view["source"]) == (PHONE, "c-1", "Asha", "api")
    second = await world.client.put("/v1/contacts/c-1", json={"phone": PHONE, "external_id": "c-1"}, headers=key)
    assert second.status_code == 200
    assert (second.json()["id"], second.json()["name"]) == (view["id"], "Asha")
    mismatch = await world.client.put("/v1/contacts/c-1", json={"phone": PHONE, "external_id": "c-9"}, headers=key)
    assert mismatch.status_code == 422
    assert mismatch.json()["errors"][0]["loc"] == ["body", "external_id"]
    bad = await world.client.put("/v1/contacts/c-2", json={"phone": "abc"}, headers=key)
    assert bad.status_code == 422 and bad.json()["errors"][0]["loc"] == ["body", "phone"]
    assert [row.after for row in await audit_rows(world.rw_engine, world.tenant_id, "contacts.upserted")] == [
        {"inserted": 1, "updated": 0, "adopted": 0, "merged": 0, "rejected": 0},
        {"inserted": 0, "updated": 1, "adopted": 0, "merged": 0, "rejected": 0},
    ]


async def test_put_contact_on_a_shared_phone_is_409(world):
    async with tenant_tx(world.rw_engine, world.tenant_id) as conn:
        for _ in range(2):
            await conn.execute(
                insert(Contact).values(id=new_id(), tenant_id=world.tenant_id, phone_e164=PHONE, source="csv")
            )
    key = await world.key("contacts:write")
    response = await world.client.post("/v1/contacts:bulkUpsert", json={"contacts": [{"phone": PHONE}]}, headers=key)
    assert response.json()["issues"][0] == {
        "row": 1,
        "code": "ambiguous_phone",
        "message": "ambiguous: supply external_id",
        "field": "external_id",
    }
    put = await world.client.put("/v1/contacts/c-7", json={"phone": PHONE}, headers=key)
    assert (put.status_code, put.json()["code"]) == (409, "ambiguous_phone")
    assert await contact_count(world.rw_engine, world.tenant_id) == 2


async def test_bulk_upsert_of_501_rows_is_422(world):
    key = await world.key("contacts:write")
    rows = [{"phone": f"+9190000{n:05d}"} for n in range(501)]
    response = await world.client.post("/v1/contacts:bulkUpsert", json={"contacts": rows}, headers=key)
    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["body", "contacts"]
    ok = await world.client.post(
        "/v1/contacts:bulkUpsert", json={"contacts": [{"phone": PHONE}, {"phone": "nope"}]}, headers=key
    )
    assert ok.status_code == 200
    assert (ok.json()["inserted"], ok.json()["rejected"], ok.json()["issues"][0]["row"]) == (1, 1, 2)


async def test_read_scope_reads_contacts_but_cannot_write(world):
    key = await world.key("read")
    assert (await world.client.get("/v1/contacts", headers=key)).status_code == 200
    response = await world.client.put("/v1/contacts/c-1", json={"phone": PHONE}, headers=key)
    assert (response.status_code, response.json()["code"]) == (403, "scope_missing")


async def test_attributes_replace_and_validate(world):
    editor = await world.session("editor")
    saved = await world.client.put("/v1/contact-attributes", json=[PLAN, VISITS], headers=editor)
    assert saved.status_code == 200 and [a["key"] for a in saved.json()] == ["plan", "visits"]
    listed = await world.client.get("/v1/contact-attributes", headers=editor)
    assert [a["key"] for a in listed.json()] == ["plan", "visits"]
    duplicate = await world.client.put("/v1/contact-attributes", json=[PLAN, PLAN], headers=editor)
    assert duplicate.status_code == 422
    assert duplicate.json()["errors"][0]["loc"] == ["body", 1, "key"]
    too_many = [VISITS | {"key": f"k{n}"} for n in range(101)]
    over = await world.client.put("/v1/contact-attributes", json=too_many, headers=editor)
    assert over.status_code == 422 and over.json()["errors"][0]["loc"] == ["body"]
    replaced = await world.client.put("/v1/contact-attributes", json=[VISITS], headers=editor)
    assert [a["key"] for a in replaced.json()] == ["visits"]
    audits = await audit_rows(world.rw_engine, world.tenant_id, "contact_attributes.replaced")
    assert [
        ([a["key"] for a in r.before["attributes"]], [a["key"] for a in r.after["attributes"]]) for r in audits
    ] == [
        ([], ["plan", "visits"]),
        (["plan", "visits"], ["visits"]),
    ]


async def test_removing_an_attribute_used_by_a_rule_is_409(world):
    editor = await world.session("editor")
    assert (await world.client.put("/v1/contact-attributes", json=[PLAN, VISITS], headers=editor)).status_code == 200
    condition = {"all": [{"not": {"field": "callee.attributes.plan", "op": "eq", "value": "plus"}}]}
    async with tenant_tx(world.rw_engine, world.tenant_id) as conn:
        await conn.execute(
            insert(RoutingRuleRow).values(
                id=new_id(),
                tenant_id=world.tenant_id,
                position=1,
                name="Plus members",
                conditions=condition,
                agent_id=world.agent_id,
            )
        )
    removed = await world.client.put("/v1/contact-attributes", json=[VISITS], headers=editor)
    assert (removed.status_code, removed.json()["code"]) == (409, "attribute_in_use")
    assert "Plus members" in removed.json()["message"] and "plan" in removed.json()["message"]
    retyped = await world.client.put(
        "/v1/contact-attributes", json=[PLAN | {"type": "string", "enum_values": None}, VISITS], headers=editor
    )
    assert retyped.status_code == 409
    narrowed = await world.client.put(
        "/v1/contact-attributes", json=[PLAN | {"enum_values": ["basic"]}, VISITS], headers=editor
    )
    assert (narrowed.status_code, narrowed.json()["code"]) == (409, "attribute_in_use")
    assert "Plus members" in narrowed.json()["message"]
    widened = PLAN | {"label": "Tier", "enum_values": ["basic", "plus", "gold"]}
    relabelled = await world.client.put("/v1/contact-attributes", json=[widened], headers=editor)
    assert relabelled.status_code == 200
    dropped_unused = await world.client.put(
        "/v1/contact-attributes", json=[PLAN | {"enum_values": ["plus"]}], headers=editor
    )
    assert dropped_unused.status_code == 200


async def test_contact_reads_are_audited(world):
    key = await world.key("contacts:write")
    created = (await world.client.put("/v1/contacts/c-1", json={"phone": PHONE}, headers=key)).json()
    await world.client.put("/v1/contacts/c-2", json={"phone": OTHER}, headers=key)
    analyst = await world.session("analyst")
    page = await world.client.get("/v1/contacts", params={"phone": "9000000031"}, headers=analyst)
    assert page.status_code == 200
    assert [c["id"] for c in page.json()["items"]] == [created["id"]] and page.json()["next_cursor"] is None
    by_external = await world.client.get("/v1/contacts", params={"external_id": "c-2"}, headers=analyst)
    assert [c["external_id"] for c in by_external.json()["items"]] == ["c-2"]
    detail = await world.client.get(f"/v1/contacts/{created['id']}", headers=analyst)
    assert detail.status_code == 200 and detail.json()["phone_e164"] == PHONE
    missing = await world.client.get(f"/v1/contacts/{new_id()}", headers=analyst)
    assert (missing.status_code, missing.json()["code"]) == (404, "not_found")
    listed = await audit_rows(world.rw_engine, world.tenant_id, "contacts.listed")
    assert [row.after for row in listed] == [
        {"filter": {"phone": PHONE}, "count": 1},
        {"filter": {"external_id": "c-2"}, "count": 1},
    ]
    [viewed] = await audit_rows(world.rw_engine, world.tenant_id, "contact.viewed")
    assert (viewed.resource_type, viewed.resource_id, viewed.actor_kind) == ("contact", created["id"], "user")


async def test_contacts_page_by_cursor(world):
    key = await world.key("contacts:write")
    rows = [{"phone": f"+9190000001{n:02d}", "external_id": f"c-{n}"} for n in range(55)]
    assert (await world.client.post("/v1/contacts:bulkUpsert", json={"contacts": rows}, headers=key)).status_code == 200
    first = (await world.client.get("/v1/contacts", headers=key)).json()
    assert len(first["items"]) == 50 and first["next_cursor"] is not None
    second = (await world.client.get("/v1/contacts", params={"cursor": first["next_cursor"]}, headers=key)).json()
    assert len(second["items"]) == 5 and second["next_cursor"] is None
    ids = [c["id"] for c in first["items"] + second["items"]]
    assert len(set(ids)) == 55 and ids == sorted(ids)
    bad = await world.client.get("/v1/contacts", params={"cursor": "nope"}, headers=key)
    assert bad.status_code == 422 and bad.json()["errors"][0]["loc"] == ["query", "cursor"]


async def test_frozen_tenant_refuses_contact_writes(world):
    editor = await world.session("editor")
    async with tenant_tx(world.rw_engine, world.tenant_id) as conn:
        await conn.execute(update(Tenant).values(status="frozen"))
    writes = [
        world.client.put("/v1/contacts/c-1", json={"phone": PHONE}, headers=editor),
        world.client.post("/v1/contacts:bulkUpsert", json={"contacts": [{"phone": PHONE}]}, headers=editor),
        world.client.post("/v1/contacts/import", files=csv_file(f"phone\n{PHONE}\n"), headers=editor),
        world.client.put("/v1/contact-attributes", json=[PLAN], headers=editor),
    ]
    for write in writes:
        response = await write
        assert (response.status_code, response.json()["code"]) == (403, "tenant_frozen")
    assert (await world.client.get("/v1/contacts", headers=editor)).status_code == 200


async def test_put_contact_database_refusal_is_422(world, monkeypatch):
    async def refuse(*args, **kwargs):
        raise DataError("insert", {}, ValueError("invalid byte sequence"))

    monkeypatch.setattr(contacts_api, "upsert_contact", refuse)
    key = await world.key("contacts:write")
    response = await world.client.put("/v1/contacts/c-1", json={"phone": PHONE}, headers=key)
    assert (response.status_code, response.json()["code"]) == (422, "row_invalid")
