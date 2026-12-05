from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import httpx
import psycopg
import pytest
from engine_harness import (
    CALL_UUID,
    FIXED_NOW,
    REQUEST_UUID,
    VOICE_BASE,
    SeededTenant,
    engine_client,
    engine_deps,
    engine_settings,
    outbound_dialing,
    post_signed,
    seed_outbound_tenant,
)
from factories import heartbeat
from plivo_forms import (
    BUSY,
    CONCURRENCY,
    NO_ANSWER,
    REJECTED,
    RING_TIMEOUT,
    outbound_answer_form,
    outbound_hangup_form,
    sign_post,
)
from psycopg.rows import dict_row
from structlog.testing import capture_logs

from kahiye.core.kms import LocalKms
from kahiye.core.tokens import mint_token

KMS = LocalKms(bytes(range(32)))
OTHER_UUID = "00000000-0000-4000-8000-000000000002"
UNKNOWN_FAILURE: dict[str, Any] = {
    "call_status": "failed",
    "cause_name": "Invalid Destination Address",
    "cause_code": "8011",
    "answered": False,
}
NOT_ANSWERED_AT = datetime(2026, 10, 5, 6, 30, 30, tzinfo=UTC)
ROW = (
    "select status, ended_reason, ended_at, not_before, carrier_call_id, carrier_request_id, placed_at,"
    " billable_seconds, carrier_cause_code, carrier_ended_at, engine_replica, post_call_status"
    " from app.calls where id = %s"
)


@pytest.fixture
async def deps(pg):
    async with engine_deps(engine_settings(pg)) as deps:
        deps.clock = lambda: FIXED_NOW
        yield deps


@pytest.fixture
async def client(deps):
    async with engine_client(deps) as client:
        yield client


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    await heartbeat(rw_engine, "local", cap=6)
    return await seed_outbound_tenant(rw_engine, KMS)


def row(pg, call_id: UUID) -> dict[str, Any]:
    with psycopg.connect(pg.superuser_dsn) as conn, conn.cursor(row_factory=dict_row) as cursor:
        found = cursor.execute(ROW, (call_id,)).fetchone()
    assert found is not None
    return found


def fetch(pg, query: LiteralString, call_id: UUID) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(query, (call_id,)).fetchall()


def slots(pg, call_id: UUID) -> list[tuple[Any, ...]]:
    return fetch(pg, "select replica_id, release_reason from app.engine_slots where call_id = %s", call_id)


def events(pg, call_id: UUID) -> list[tuple[Any, ...]]:
    return fetch(pg, "select seq, type, payload from app.call_events where call_id = %s order by seq", call_id)


def jobs(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute("select task_name, queueing_lock from procrastinate_jobs").fetchall()


def superuser(pg, query: LiteralString, *params: Any) -> None:
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute(query, params)


def hangup_path(answer_path: str) -> str:
    return answer_path.replace("/plivo/answer/outbound/", "/plivo/hangup/")


async def hang_up(
    client: httpx.AsyncClient,
    answer_path: str,
    *,
    call_uuid: str = CALL_UUID,
    request_uuid: str = REQUEST_UUID,
    **form: Any,
) -> httpx.Response:
    hangup = outbound_hangup_form(call_uuid, request_uuid=request_uuid, **form)
    response = await post_signed(client, hangup_path(answer_path), hangup)
    assert (response.status_code, response.content) == (200, b"")
    return response


async def answered(client: httpx.AsyncClient, answer_path: str) -> None:
    form = outbound_answer_form(CALL_UUID, request_uuid=REQUEST_UUID)
    assert "<Stream " in (await post_signed(client, answer_path, form)).text


@pytest.mark.parametrize(
    ("form", "reason", "code"),
    [
        (BUSY, "busy", "3010"),
        (NO_ANSWER, "no_answer", "3000"),
        (RING_TIMEOUT, "no_answer", "6010"),
        (REJECTED, "callee_rejected", "3020"),
        (UNKNOWN_FAILURE, "other", "8011"),
    ],
)
async def test_busy_no_answer_and_rejected_end_not_connected(pg, deps, client, tenant, form, reason, code):
    call_id, path = await outbound_dialing(deps, tenant)
    with capture_logs() as logs:
        await hang_up(client, path, **form)
    found = row(pg, call_id)
    assert (found["status"], found["ended_reason"], found["ended_at"]) == ("not_connected", reason, NOT_ANSWERED_AT)
    assert (found["billable_seconds"], found["carrier_cause_code"], found["carrier_ended_at"]) == (
        0,
        code,
        NOT_ANSWERED_AT,
    )
    assert (found["carrier_call_id"], found["carrier_request_id"], found["post_call_status"]) == (
        CALL_UUID,
        REQUEST_UUID,
        None,
    )
    assert slots(pg, call_id) == [("local", "not_connected")]
    assert (events(pg, call_id), jobs(pg)) == ([], [])
    [recorded] = [log for log in logs if log["event"] == "hangup_recorded"]
    assert (recorded["status"], recorded["cause_code"], recorded["call_status"], recorded["cause_name"]) == (
        "dialing",
        code,
        form["call_status"],
        form["cause_name"],
    )


async def test_hangup_resolves_dialing_unknown(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    superuser(pg, "update app.calls set status = 'dialing_unknown', carrier_request_id = null where id = %s", call_id)
    await hang_up(client, path, **NO_ANSWER)
    assert (row(pg, call_id)["status"], row(pg, call_id)["ended_reason"]) == ("not_connected", "no_answer")
    assert slots(pg, call_id) == [("local", "not_connected")]


async def test_5030_on_a_never_answered_call_requeues_with_backoff(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    await hang_up(client, path, **CONCURRENCY)
    found = row(pg, call_id)
    assert (found["status"], found["not_before"], found["ended_reason"]) == (
        "queued",
        FIXED_NOW + timedelta(seconds=30),
        None,
    )
    cleared = ("carrier_call_id", "carrier_request_id", "placed_at", "billable_seconds", "carrier_cause_code")
    assert [found[column] for column in cleared] == [None] * len(cleared)
    assert slots(pg, call_id) == [("local", "not_connected")]
    rejected = {"attempt": 1, "request_uuid": REQUEST_UUID, "call_uuid": CALL_UUID}
    assert events(pg, call_id) == [(1, "carrier_concurrency_rejected", rejected)]
    assert jobs(pg) == []


async def test_hangup_before_the_media_claim_ends_the_outbound_call_once(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    await answered(client, path)
    await hang_up(client, path)
    await hang_up(client, path)
    found = row(pg, call_id)
    assert (found["status"], found["ended_reason"], found["post_call_status"]) == ("ended", "callee_hangup", "pending")
    assert (found["billable_seconds"], found["carrier_cause_code"]) == (120, "4000")
    assert slots(pg, call_id) == [("local", "unclaimed")]
    assert [(seq, type_) for seq, type_, _ in events(pg, call_id)] == [(1, "call_ended")]
    assert jobs(pg) == [("postcall", f"postcall:{call_id}")]


async def test_hangup_for_an_in_progress_call_only_fills_carrier_columns(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    await answered(client, path)
    superuser(pg, "update app.calls set status = 'in_progress' where id = %s", call_id)
    await hang_up(client, path)
    found = row(pg, call_id)
    assert (found["status"], found["ended_reason"], found["billable_seconds"], found["carrier_cause_code"]) == (
        "in_progress",
        None,
        120,
        "4000",
    )
    assert slots(pg, call_id) == [("local", None)]
    assert (events(pg, call_id), jobs(pg)) == ([], [])


async def test_mapped_code_reclassifies_an_ended_outbound_call(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    await answered(client, path)
    superuser(pg, "update app.calls set status = 'ended', ended_reason = 'callee_hangup' where id = %s", call_id)
    await hang_up(client, path, cause_name="Media Anchoring Failed", cause_code="4590")
    await hang_up(client, path, cause_name="Media Anchoring Failed", cause_code="4590")
    assert (row(pg, call_id)["ended_reason"], row(pg, call_id)["carrier_cause_code"]) == ("carrier_error", "4590")
    assert events(pg, call_id) == [(1, "carrier_error", {"code": "4590", "detail": "anchoring"})]


async def test_hangup_for_a_previous_attempt_is_ignored(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    requeued, requeued_path = await outbound_dialing(deps, tenant)
    before = row(pg, call_id)
    with capture_logs() as logs:
        await hang_up(client, path, request_uuid="22222222-2222-4222-8222-222222222209", **NO_ANSWER)
        assert row(pg, call_id) == before
        await answered(client, path)
        bound = row(pg, call_id)
        await hang_up(client, path, call_uuid=OTHER_UUID)
        assert row(pg, call_id) == bound
        await hang_up(client, requeued_path, call_uuid=OTHER_UUID, **CONCURRENCY)
        after_requeue = row(pg, requeued)
        await hang_up(client, requeued_path, call_uuid=OTHER_UUID, **CONCURRENCY)
        assert (after_requeue["status"], row(pg, requeued)) == ("queued", after_requeue)
        superuser(pg, "update app.calls set status = 'dialing' where id = %s", requeued)
        redialled = row(pg, requeued)
        await hang_up(client, requeued_path, call_uuid=OTHER_UUID, **NO_ANSWER)
    assert (row(pg, requeued), slots(pg, requeued)) == (redialled, [("local", "not_connected")])
    assert [type_ for _, type_, _ in events(pg, requeued)] == ["carrier_concurrency_rejected"]
    previous = [log["status"] for log in logs if log["event"] == "hangup_for_previous_attempt"]
    assert previous == ["dialing", "answering", "queued", "dialing"]


async def test_hangup_token_and_signature_checks(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    before = row(pg, call_id)
    media = mint_token(
        deps.settings, call_id=call_id, tenant_id=tenant.tenant_id, purpose="media", ttl_s=60, now=FIXED_NOW.timestamp()
    )
    form = outbound_hangup_form(CALL_UUID, request_uuid=REQUEST_UUID, **NO_ANSWER)
    target = hangup_path(path)
    responses = [
        await post_signed(client, "/plivo/hangup/v1.not-a-token", form),
        await post_signed(client, f"/plivo/hangup/{media}", form),
        await client.post(target, data=form, headers=sign_post(VOICE_BASE + target, form, token="rotated-token")),
        await client.post(target, data=form, headers={}),
    ]
    assert [(r.status_code, r.content) for r in responses] == [(403, b"")] * 4
    deps.clock = lambda: FIXED_NOW + timedelta(seconds=1590)
    assert (await post_signed(client, target, form)).status_code == 410
    assert row(pg, call_id) == before


async def test_application_hangup_for_an_outbound_leg_is_harmless(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    await answered(client, path)
    before = row(pg, call_id)
    with capture_logs() as logs:
        response = await post_signed(
            client, "/plivo/hangup", outbound_hangup_form(CALL_UUID, request_uuid=REQUEST_UUID)
        )
    assert (response.status_code, row(pg, call_id)) == (200, before)
    assert [log["event"] for log in logs] == ["hangup_for_unknown_number"]
