from datetime import UTC, datetime
from typing import Any

import httpx
import psycopg
import pytest
from engine_harness import (
    VOICE_BASE,
    SeededTenant,
    engine_client,
    engine_deps,
    engine_settings,
    post_signed,
    seed_inbound_tenant,
)
from factories import heartbeat, insert_call
from plivo_forms import answer_form, hangup_form, sign_post
from sqlalchemy import Row, insert, select, update
from structlog.testing import capture_logs

from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call, CallEvent
from kahiye.core.models.telephony import PhoneNumber
from kahiye.postcall import finish_call

KMS = LocalKms(bytes(range(32)))
CALL_UUID = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
async def deps(pg):
    async with engine_deps(engine_settings(pg)) as deps:
        yield deps


@pytest.fixture
async def client(deps):
    async with engine_client(deps) as client:
        yield client


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    await heartbeat(rw_engine, "local", cap=6)
    return await seed_inbound_tenant(rw_engine, KMS)


async def hang_up(client: httpx.AsyncClient, **overrides: str) -> httpx.Response:
    return await post_signed(client, "/plivo/hangup", hangup_form(CALL_UUID, **overrides))


async def answered(client: httpx.AsyncClient) -> None:
    assert "<Stream " in (await post_signed(client, "/plivo/answer", answer_form(CALL_UUID))).text


async def the_call(engine, tenant: SeededTenant) -> Row[Any]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        return (await conn.execute(select(Call).where(Call.carrier_call_id == CALL_UUID))).one()


async def events(engine, tenant: SeededTenant) -> list[tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        rows = await conn.execute(select(CallEvent.seq, CallEvent.type, CallEvent.payload).order_by(CallEvent.seq))
        return [tuple(row) for row in rows]


def slots(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute("select replica_id, release_reason from app.engine_slots").fetchall()


def jobs(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute("select task_name, queueing_lock from procrastinate_jobs").fetchall()


async def test_hangup_fills_billing_columns_from_the_golden_form(pg, rw_engine, client, tenant):
    await insert_call(rw_engine, tenant.tenant_id, direction="inbound", status="in_progress", carrier_call_id=CALL_UUID)
    response = await hang_up(client)
    assert (response.status_code, response.content) == (200, b"")
    row = await the_call(rw_engine, tenant)
    assert (row.billable_seconds, row.carrier_cause_code, row.carrier_ended_at) == (
        30,
        "4000",
        datetime(2026, 9, 27, 8, 21, 42, tzinfo=UTC),
    )
    assert (row.status, row.ended_reason, row.post_call_status) == ("in_progress", None, None)
    assert await events(rw_engine, tenant) == []
    assert jobs(pg) == []


async def test_hangup_before_the_media_claim_ends_the_call_once_and_releases_its_slot(pg, rw_engine, client, tenant):
    await answered(client)
    for _ in range(2):
        assert (await hang_up(client)).status_code == 200
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.post_call_status, row.billable_seconds) == (
        "ended",
        "callee_hangup",
        "pending",
        30,
    )
    assert row.ended_at is not None
    assert await events(rw_engine, tenant) == [
        (1, "call_ended", {"ended_reason": "callee_hangup", "source": "hangup_webhook"})
    ]
    assert slots(pg) == [("local", "unclaimed")]
    assert jobs(pg) == [("postcall", f"postcall:{row.id}")]


async def test_anchoring_cause_ends_an_unclaimed_call_as_carrier_error(pg, rw_engine, client, tenant):
    await answered(client)
    for _ in range(2):
        assert (await hang_up(client, HangupCauseCode="4590", HangupCause="MEDIA_ANCHORING")).status_code == 200
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.carrier_cause_code) == ("ended", "carrier_error", "4590")
    assert await events(rw_engine, tenant) == [
        (1, "call_ended", {"ended_reason": "carrier_error", "source": "hangup_webhook"}),
        (2, "carrier_error", {"code": "4590", "detail": "anchoring"}),
    ]
    assert slots(pg) == [("local", "unclaimed")]


async def test_concurrency_cause_is_recorded(rw_engine, client, tenant):
    await answered(client)
    await hang_up(client, HangupCauseCode="5030")
    row = await the_call(rw_engine, tenant)
    assert (row.ended_reason, row.carrier_cause_code) == ("carrier_error", "5030")
    assert (await events(rw_engine, tenant))[-1] == (2, "carrier_error", {"code": "5030", "detail": "concurrency"})


async def test_hangup_keeps_an_engine_finalised_reason(pg, rw_engine, client, tenant):
    await insert_call(
        rw_engine,
        tenant.tenant_id,
        direction="inbound",
        status="ended",
        ended_reason="goals_met",
        post_call_status="done",
        carrier_call_id=CALL_UUID,
    )
    await hang_up(client, HangupCauseCode="4590", BillDuration="61")
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.post_call_status, row.billable_seconds, row.carrier_cause_code) == (
        "ended",
        "goals_met",
        "done",
        61,
        "4590",
    )
    assert await events(rw_engine, tenant) == [(1, "carrier_error", {"code": "4590", "detail": "anchoring"})]
    assert jobs(pg) == []


async def test_hangup_reclassifies_a_callee_hangup_with_a_carrier_cause(rw_engine, client, tenant):
    call_id = await insert_call(
        rw_engine,
        tenant.tenant_id,
        direction="inbound",
        status="ended",
        ended_reason="callee_hangup",
        carrier_call_id=CALL_UUID,
    )
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        call_ended = {"id": new_id(), "tenant_id": tenant.tenant_id, "call_id": call_id, "seq": 4, "type": "call_ended"}
        await conn.execute(insert(CallEvent).values(call_ended))
    await hang_up(client, HangupCauseCode="2070")
    row = await the_call(rw_engine, tenant)
    assert (row.ended_reason, row.carrier_cause_code) == ("carrier_error", "2070")
    assert (await events(rw_engine, tenant))[-1] == (5, "carrier_error", {"code": "2070", "detail": "anchoring"})


async def test_hangup_on_a_live_call_reclassifies_the_engine_finalise(pg, rw_engine, deps, client, tenant):
    call_id = await insert_call(
        rw_engine, tenant.tenant_id, direction="inbound", status="in_progress", carrier_call_id=CALL_UUID
    )
    assert (await hang_up(client, HangupCauseCode="4590", HangupCause="MEDIA_ANCHORING")).status_code == 200
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.carrier_cause_code) == ("in_progress", None, "4590")
    assert await events(rw_engine, tenant) == []
    assert await finish_call(
        rw_engine,
        deps.jobs,
        tenant_id=tenant.tenant_id,
        call_id=call_id,
        ended_reason="callee_hangup",
        slot_reason="completed",
        source="engine",
    )
    assert (await hang_up(client, HangupCauseCode="4590", HangupCause="MEDIA_ANCHORING")).status_code == 200
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.post_call_status) == ("ended", "carrier_error", "pending")
    assert await events(rw_engine, tenant) == [
        (1, "call_ended", {"ended_reason": "carrier_error", "source": "engine"}),
        (2, "carrier_error", {"code": "4590", "detail": "anchoring"}),
    ]
    assert jobs(pg) == [("postcall", f"postcall:{call_id}")]


async def test_hangup_for_an_unknown_call_uuid_is_200(rw_engine, client, tenant):
    with capture_logs() as logs:
        response = await hang_up(client)
    assert (response.status_code, response.content) == (200, b"")
    assert [(log["event"], log["log_level"]) for log in logs] == [("hangup_for_unknown_call", "info")]


async def test_hangup_for_a_released_number_is_200_with_a_warning(rw_engine, client, tenant):
    await insert_call(rw_engine, tenant.tenant_id, direction="inbound", status="in_progress", carrier_call_id=CALL_UUID)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(update(PhoneNumber).values(released_at=datetime.now(UTC)))
    with capture_logs() as logs:
        response = await hang_up(client)
    assert (response.status_code, response.content) == (200, b"")
    assert [(log["event"], log["log_level"]) for log in logs] == [("hangup_for_unknown_number", "warning")]
    assert (await the_call(rw_engine, tenant)).billable_seconds is None


async def test_hangup_with_a_bad_signature_is_403(rw_engine, client, tenant):
    await insert_call(rw_engine, tenant.tenant_id, direction="inbound", status="answering", carrier_call_id=CALL_UUID)
    form = hangup_form(CALL_UUID)
    for headers in (sign_post(VOICE_BASE + "/plivo/hangup", form, token="rotated-token"), {}):
        response = await client.post("/plivo/hangup", data=form, headers=headers)
        assert (response.status_code, response.content) == (403, b"")
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.billable_seconds) == ("answering", None)


async def test_hangup_on_a_rejected_row_fills_its_billing(pg, rw_engine, client, tenant):
    await insert_call(
        rw_engine,
        tenant.tenant_id,
        direction="inbound",
        status="rejected",
        ended_reason="capacity",
        carrier_call_id=CALL_UUID,
    )
    await hang_up(client, BillDuration="42", HangupSource="Callee")
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.billable_seconds, row.post_call_status) == (
        "rejected",
        "capacity",
        42,
        None,
    )
    assert (await events(rw_engine, tenant), jobs(pg)) == ([], [])
