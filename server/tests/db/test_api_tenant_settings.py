from collections.abc import AsyncIterator
from datetime import UTC, datetime

import procrastinate
import psycopg
import pytest
from api_harness import ApiClient, api_client, make_api_deps, sign_in, unique
from factories import insert_phone_number, insert_tenant
from sqlalchemy import select, update

from kahiye.api.permissions import Role
from kahiye.core.db import tenant_tx
from kahiye.core.models.telephony import PhoneNumber
from kahiye.core.models.tenancy import AuditLog, Tenant
from kahiye.jobs import app as jobs_app

BEFORE_FLOOR = datetime(2027, 5, 12, 18, 29, tzinfo=UTC)
ON_FLOOR = datetime(2027, 5, 12, 18, 30, tzinfo=UTC)
ATTESTATION = {"by": "counsel", "at": "2027-05-01T00:00:00Z", "note": "outside the floor"}
FALLBACK = "+919000000011"


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


def client_at(now: datetime):
    @pytest.fixture
    async def make(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[ApiClient]:
        async with api_client(make_api_deps(pg, rw_engine, auth_engine, jobs, clock=lambda: now)) as client:
            yield client

    return make


early = client_at(BEFORE_FLOOR)
late = client_at(ON_FLOOR)


async def setup(client, auth_engine, rw_engine, role: Role = "admin"):
    tid = (await insert_tenant(rw_engine, slug=unique("t"))).tenant_id
    who = await sign_in(client, auth_engine, rw_engine, email=f"{unique(role)}@x.test", role=role, tenant_id=tid)
    return tid, who


async def stored(rw_engine, tid):
    async with tenant_tx(rw_engine, tid) as conn:
        return await conn.scalar(select(Tenant.settings)) or {}


async def job_names(pg):
    with psycopg.connect(pg.superuser_dsn) as conn:
        return sorted(row[0] for row in conn.execute("select task_name from procrastinate_jobs"))


async def test_floor_not_enforced_before_2027_05_13(early, auth_engine, rw_engine):
    tid, admin = await setup(early, auth_engine, rw_engine)
    response = await early.patch(
        "/v1/tenant/settings", json={"retention": {"recordings_days": 90}}, headers=admin.headers(True)
    )
    assert response.status_code == 200
    body = response.json()
    assert body["settings"]["retention"]["recordings_days"] == 90
    assert body["retention_floor"] == {"from": "2027-05-13", "days": 365, "applies": False}


async def test_floor_refuses_below_365_from_2027_05_13(late, auth_engine, rw_engine):
    tid, admin = await setup(late, auth_engine, rw_engine)
    response = await late.patch(
        "/v1/tenant/settings", json={"retention": {"recordings_days": 90}}, headers=admin.headers(True)
    )
    body = response.json()
    assert (response.status_code, body["code"]) == (422, "retention_below_floor")
    assert body["errors"][0]["loc"] == ["body", "retention", "recordings_days"]
    assert (await stored(rw_engine, tid)).get("retention") is None
    ok = await late.patch(
        "/v1/tenant/settings", json={"retention": {"recordings_days": 365}}, headers=admin.headers(True)
    )
    assert ok.status_code == 200 and ok.json()["retention_floor"]["applies"] is True


async def test_floor_refuses_transcripts_below_floor_too(late, auth_engine, rw_engine):
    _, admin = await setup(late, auth_engine, rw_engine)
    response = await late.patch(
        "/v1/tenant/settings", json={"retention": {"transcripts_days": 30}}, headers=admin.headers(True)
    )
    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["body", "retention", "transcripts_days"]


async def test_attestation_allows_below_floor(late, auth_engine, rw_engine):
    tid, admin = await setup(late, auth_engine, rw_engine)
    response = await late.patch(
        "/v1/tenant/settings",
        json={"retention": {"recordings_days": 90, "floor_attestation": ATTESTATION}},
        headers=admin.headers(True),
    )
    assert response.status_code == 200
    assert (await stored(rw_engine, tid))["retention"]["floor_attestation"]["by"] == str(admin.user_id)


async def test_the_server_stamps_who_attested_and_when(late, auth_engine, rw_engine):
    tid, admin = await setup(late, auth_engine, rw_engine)
    body = {"retention": {"recordings_days": 90, "floor_attestation": ATTESTATION}}
    response = await late.patch("/v1/tenant/settings", json=body, headers=admin.headers(True))
    assert response.status_code == 200, response.text
    stamped = {"by": str(admin.user_id), "at": "2027-05-12T18:30:00Z", "note": "outside the floor"}
    assert response.json()["settings"]["retention"]["floor_attestation"] == stamped
    other = await sign_in(late, auth_engine, rw_engine, email=f"{unique('admin')}@x.test", role="admin", tenant_id=tid)
    resent = {"retention": {"recordings_days": 60, "floor_attestation": stamped | {"by": "someone", "at": None}}}
    assert (await late.patch("/v1/tenant/settings", json=resent, headers=other.headers(True))).status_code == 200
    assert (await stored(rw_engine, tid))["retention"]["floor_attestation"] == stamped
    renoted = {"retention": {"recordings_days": 60, "floor_attestation": {"note": "counsel re-signed"}}}
    again = await late.patch("/v1/tenant/settings", json=renoted, headers=other.headers(True))
    assert again.json()["settings"]["retention"]["floor_attestation"]["by"] == str(other.user_id)


async def test_attestation_note_is_capped(late, auth_engine, rw_engine):
    _, admin = await setup(late, auth_engine, rw_engine)
    body = {"retention": {"recordings_days": 90, "floor_attestation": {"note": "x" * 501}}}
    response = await late.patch("/v1/tenant/settings", json=body, headers=admin.headers(True))
    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["body", "retention", "floor_attestation", "note"]


async def test_clearing_the_attestation_rechecks_the_stored_retention(late, auth_engine, rw_engine):
    tid, admin = await setup(late, auth_engine, rw_engine)
    attested = {"recordings_days": 90, "transcripts_days": 30, "floor_attestation": ATTESTATION}
    assert (
        await late.patch("/v1/tenant/settings", json={"retention": attested}, headers=admin.headers(True))
    ).status_code == 200
    cleared = await late.patch(
        "/v1/tenant/settings", json={"retention": {"floor_attestation": None}}, headers=admin.headers(True)
    )
    body = cleared.json()
    assert (cleared.status_code, body["code"]) == (422, "retention_below_floor")
    assert [e["loc"][-1] for e in body["errors"]] == ["recordings_days", "transcripts_days"]
    assert (await stored(rw_engine, tid))["retention"]["floor_attestation"]["by"] == str(admin.user_id)
    raised = {"recordings_days": 365, "transcripts_days": 365, "floor_attestation": None}
    ok = await late.patch("/v1/tenant/settings", json={"retention": raised}, headers=admin.headers(True))
    assert (ok.status_code, ok.json()["settings"]["retention"]["floor_attestation"]) == (200, None)


async def test_editor_cannot_write_settings(early, auth_engine, rw_engine):
    tid, editor = await setup(early, auth_engine, rw_engine, role="editor")
    denied = await early.patch("/v1/tenant/settings", json={"recording_default": "off"}, headers=editor.headers(True))
    assert (denied.status_code, denied.json()["code"]) == (403, "role_insufficient")
    read = await early.get("/v1/tenant/settings", headers=editor.headers(False))
    assert read.status_code == 200
    assert read.json()["settings"]["recording_default"] == "on"


async def test_frozen_tenant_refuses_settings_writes(early, auth_engine, rw_engine):
    tid, admin = await setup(early, auth_engine, rw_engine)
    async with tenant_tx(rw_engine, tid) as conn:
        await conn.execute(update(Tenant).values(status="frozen"))
    response = await early.patch("/v1/tenant/settings", json={"recording_default": "off"}, headers=admin.headers(True))
    assert (response.status_code, response.json()["code"]) == (403, "tenant_frozen")


async def test_unknown_fields_are_refused(early, auth_engine, rw_engine):
    _, admin = await setup(early, auth_engine, rw_engine)
    response = await early.patch(
        "/v1/tenant/settings", json={"personal_data_enabled": True}, headers=admin.headers(True)
    )
    assert response.status_code == 422


async def test_clearing_fallback_with_inbound_enabled_is_refused(early, auth_engine, rw_engine):
    tid, admin = await setup(early, auth_engine, rw_engine)
    await early.patch(
        "/v1/tenant/settings", json={"fallback_e164": FALLBACK, "fallback_locale": "hi-IN"}, headers=admin.headers(True)
    )
    number = await insert_phone_number(rw_engine, tid, e164="+919000000012", inbound_enabled=True)
    refused = await early.patch("/v1/tenant/settings", json={"fallback_e164": None}, headers=admin.headers(True))
    assert (refused.status_code, refused.json()["code"]) == (422, "fallback_in_use")
    assert (await stored(rw_engine, tid))["fallback_e164"] == FALLBACK
    async with tenant_tx(rw_engine, tid) as conn:
        await conn.execute(update(PhoneNumber).where(PhoneNumber.id == number).values(inbound_enabled=False))
    cleared = await early.patch("/v1/tenant/settings", json={"fallback_e164": None}, headers=admin.headers(True))
    assert cleared.status_code == 200 and cleared.json()["settings"]["fallback_e164"] is None


async def test_brand_change_defers_prerender_and_fallback_publish(pg, early, auth_engine, rw_engine):
    tid, admin = await setup(early, auth_engine, rw_engine)
    response = await early.patch("/v1/tenant/settings", json={"brand": {"hi-IN": "Acme"}}, headers=admin.headers(True))
    assert response.status_code == 200
    assert await job_names(pg) == ["audio.prerender", "publish_fallback_xml"]


async def test_unrelated_change_defers_nothing(pg, early, auth_engine, rw_engine):
    _, admin = await setup(early, auth_engine, rw_engine)
    await early.patch(
        "/v1/tenant/settings",
        json={"recording_default": "off", "default_inbound_reserve_slots": 5},
        headers=admin.headers(True),
    )
    assert await job_names(pg) == []
    view = (await early.get("/v1/tenant/settings", headers=admin.headers(False))).json()
    assert (view["settings"]["recording_default"], view["settings"]["limits"]["inbound_reserve_slots"]) == ("off", 5)


async def test_settings_change_is_audited(early, auth_engine, rw_engine):
    tid, admin = await setup(early, auth_engine, rw_engine)
    await early.patch("/v1/tenant/settings", json={"recording_default": "off"}, headers=admin.headers(True))
    async with tenant_tx(rw_engine, tid) as conn:
        [row] = (await conn.execute(select(AuditLog).where(AuditLog.action == "tenant.settings_changed"))).all()
    assert (row.actor_kind, row.actor_id, row.resource_type) == ("user", admin.user_id, "tenant")
    assert row.before["recording_default"] == "on" and row.after["recording_default"] == "off"
