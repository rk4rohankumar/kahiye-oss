import base64
import json
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import procrastinate
import psycopg
import pytest
import respx
from engine_harness import (
    CALLEE,
    FIXED_NOW,
    MAKE_CALL,
    SeededTenant,
    engine_settings,
    job_deps,
    queued_intent,
    seed_inbound_tenant,
    seed_outbound_tenant,
)
from factories import PLIVO_AUTH_ID, heartbeat, insert_call, reserve, worker_app
from procrastinate.periodic import PeriodicDeferrer
from sqlalchemy import func, select, update
from structlog.testing import capture_logs

import kahiye.jobs.reconciler as reconciler
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call, CallEvent
from kahiye.core.settings import Settings
from kahiye.core.tokens import TEST_TTL_S
from kahiye.jobs import app as jobs_app
from kahiye.jobs.deps import JobDeps, open_job_deps
from kahiye.jobs.reconciler import (
    CDR_LOOKUPS_PER_TENANT,
    CDR_MAX_AGE,
    CDR_MIN_AGE,
    DIAL_REDEFER_AFTER,
    DIALING_GIVE_UP_AFTER,
    DIALING_LOOKUPS_PER_TENANT,
    DIALING_RESOLVE_AFTER,
    LOST_AFTER,
    POSTCALL_REDEFER_AFTER,
    RECONCILER_STATUSES,
    UNCLAIMED_AFTER,
    WEB_UNCLAIMED_AFTER,
    ReconcileReport,
    reconcile,
)
from kahiye.telephony.plivo.applications import PLIVO_API_BASE

KEY = base64.b64encode(bytes(range(32))).decode()
KMS = LocalKms(bytes(range(32)))
UUIDS = [f"00000000-0000-4000-8000-0000000000{n:02d}" for n in range(1, 25)]
REQUESTS = [f"22222222-2222-4222-8222-2222222222{n:02d}" for n in range(1, 25)]
CDR = {"billed_duration": 60, "hangup_cause_code": 4000, "end_time": "2026-09-28 10:00:00+05:30"}
UNANSWERED_CDR = {"billed_duration": 0, "hangup_cause_code": 3000, "end_time": "2026-10-05 12:00:30+05:30"}
UNANSWERED_AT = datetime(2026, 10, 5, 6, 30, 30, tzinfo=UTC)


def settings(pg) -> Settings:
    return Settings.model_validate(
        {"env": "test", "provider_mode": "fake", "database_url": pg.app_rw_dsn, "dev_kms_key": KEY}
    )


@pytest.fixture
async def deps(pg) -> AsyncIterator[JobDeps]:
    jobs = jobs_app.with_connector(procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn))
    async with jobs.open_async(), open_job_deps(settings(pg), jobs) as deps:
        yield deps


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    await heartbeat(rw_engine, "local", cap=6)
    return await seed_inbound_tenant(rw_engine, KMS)


def ago(seconds: float) -> Any:
    return func.now() - timedelta(seconds=seconds)


def call_path(call_uuid: str) -> str:
    return f"/v1/Account/{PLIVO_AUTH_ID}/Call/{call_uuid}/"


async def call(engine, tenant: SeededTenant, n: int, status: str, *, age_s: float = 0, **columns: Any) -> UUID:
    return await insert_call(
        engine,
        tenant.tenant_id,
        direction="inbound",
        status=status,
        carrier_call_id=UUIDS[n],
        phone_number_id=tenant.phone_number_id,
        engine_replica="local",
        created_at=ago(age_s),
        **columns,
    )


async def with_slot(engine, tenant: SeededTenant, call_id: UUID, direction: str = "inbound") -> UUID:
    assert await reserve(engine, call_id, tenant.tenant_id, direction) == "local"
    return call_id


def age_slot(pg, call_id: UUID, seconds: float) -> None:
    with psycopg.connect(pg.superuser_dsn) as conn:
        conn.execute(
            "update app.engine_slots set reserved_at = now() - make_interval(secs => %s) where call_id = %s",
            (seconds, call_id),
        )


async def ended(engine, tenant: SeededTenant, n: int, *, ended_age_s: float, status: str = "ended", **columns) -> UUID:
    reason = "callee_hangup" if status == "ended" else "capacity"
    return await call(
        engine, tenant, n, status, age_s=ended_age_s + 60, ended_reason=reason, ended_at=ago(ended_age_s), **columns
    )


def slots(pg) -> dict[UUID, str | None]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return dict(conn.execute("select call_id, release_reason from app.engine_slots").fetchall())


def jobs(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute("select task_name, args->>'call_id', status from procrastinate_jobs order by id").fetchall()


async def rows(engine, tenant: SeededTenant) -> dict[str | None, tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        result = await conn.execute(
            select(
                Call.carrier_call_id,
                Call.status,
                Call.ended_reason,
                Call.post_call_status,
                Call.billable_seconds,
                Call.carrier_cause_code,
                Call.carrier_ended_at,
            )
        )
        return {row[0]: tuple(row[1:]) for row in result}


async def events(engine, tenant: SeededTenant) -> list[tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        return [tuple(row) for row in await conn.execute(select(CallEvent.type, CallEvent.payload))]


async def test_slot_leaked_by_a_killed_call_is_released(pg, rw_engine, deps, tenant):
    killed = await with_slot(rw_engine, tenant, await ended(rw_engine, tenant, 0, ended_age_s=30))
    missing = await with_slot(rw_engine, tenant, new_id())
    live = await with_slot(
        rw_engine, tenant, await call(rw_engine, tenant, 1, "in_progress", media_started_at=func.now())
    )
    age_slot(pg, live, 600)
    report = await reconcile(deps)
    assert report == ReconcileReport(lost=0, leaked=2, unclaimed=0, redeferred=0, cdr_filled=0)
    assert slots(pg) == {killed: "leak", missing: "leak", live: None}
    assert jobs(pg) == []


async def test_answering_call_unclaimed_for_90_s_becomes_lost(pg, rw_engine, deps, tenant):
    assert LOST_AFTER == timedelta(seconds=90)
    lost = await with_slot(rw_engine, tenant, await call(rw_engine, tenant, 0, "answering", age_s=91))
    young = await with_slot(rw_engine, tenant, await call(rw_engine, tenant, 1, "answering", age_s=80))
    report = await reconcile(deps)
    assert report == ReconcileReport(lost=1, leaked=0, unclaimed=0, redeferred=0, cdr_filled=0)
    calls = await rows(rw_engine, tenant)
    assert calls[UUIDS[0]][:3] == ("ended", "lost", "pending")
    assert calls[UUIDS[1]][:3] == ("answering", None, None)
    assert slots(pg) == {lost: "unclaimed", young: None}
    assert jobs(pg) == [("postcall", str(lost), "todo")]
    assert await events(rw_engine, tenant) == [("call_ended", {"ended_reason": "lost", "source": "reconciler"})]


async def test_lost_branch_leaves_a_call_claimed_after_its_select(monkeypatch, pg, rw_engine, deps, tenant):
    claimed = await with_slot(rw_engine, tenant, await call(rw_engine, tenant, 0, "answering", age_s=91))
    finalise = reconciler.finalise_call

    async def claimed_first(conn, **kwargs: Any) -> bool:
        claim = update(Call).values(status="in_progress", media_started_at=func.now())
        await conn.execute(claim.where(Call.id == kwargs["call_id"]))
        return await finalise(conn, **kwargs)

    monkeypatch.setattr(reconciler, "finalise_call", claimed_first)
    assert await reconcile(deps) == ReconcileReport()
    assert (await rows(rw_engine, tenant))[UUIDS[0]][:3] == ("in_progress", None, None)
    assert slots(pg) == {claimed: None}
    assert jobs(pg) == [] and await events(rw_engine, tenant) == []


async def test_routing_row_older_than_90_s_becomes_lost(pg, rw_engine, deps, tenant):
    lost = await with_slot(rw_engine, tenant, await call(rw_engine, tenant, 0, "routing", age_s=91))
    assert (await reconcile(deps)).lost == 1
    assert (await rows(rw_engine, tenant))[UUIDS[0]][:3] == ("ended", "lost", "pending")
    assert slots(pg) == {lost: "unclaimed"}


async def test_unclaimed_slot_older_than_120_s_is_released(pg, rw_engine, deps, tenant):
    assert UNCLAIMED_AFTER == timedelta(seconds=120)
    stale = await with_slot(rw_engine, tenant, await call(rw_engine, tenant, 0, "routing"))
    fresh = await with_slot(rw_engine, tenant, await call(rw_engine, tenant, 1, "answering"))
    age_slot(pg, stale, 121)
    age_slot(pg, fresh, 110)
    report = await reconcile(deps)
    assert report == ReconcileReport(lost=0, leaked=0, unclaimed=1, redeferred=0, cdr_filled=0)
    assert slots(pg) == {stale: "unclaimed", fresh: None}
    assert [status for status, *_ in (await rows(rw_engine, tenant)).values()] == ["routing", "answering"]


async def test_pending_postcall_older_than_two_minutes_is_redeferred(pg, rw_engine, deps, tenant):
    assert POSTCALL_REDEFER_AFTER == timedelta(minutes=2)
    stuck = await ended(rw_engine, tenant, 0, ended_age_s=121, post_call_status="pending", carrier_ended_at=ago(121))
    await ended(rw_engine, tenant, 1, ended_age_s=100, post_call_status="pending", carrier_ended_at=ago(100))
    await ended(rw_engine, tenant, 2, ended_age_s=600, post_call_status="done", carrier_ended_at=ago(600))
    assert (await reconcile(deps)).redeferred == 1
    assert (await reconcile(deps)).redeferred == 1
    assert jobs(pg) == [("postcall", str(stuck), "todo")]


async def test_lost_hangup_webhook_is_reconciled_from_the_cdr(pg, rw_engine, deps, tenant):
    assert (CDR_MIN_AGE, CDR_MAX_AGE, CDR_LOOKUPS_PER_TENANT) == (timedelta(minutes=5), timedelta(hours=24), 20)
    await ended(rw_engine, tenant, 0, ended_age_s=301)
    await ended(rw_engine, tenant, 1, ended_age_s=3600, status="rejected")
    await ended(rw_engine, tenant, 2, ended_age_s=299)
    await ended(rw_engine, tenant, 3, ended_age_s=86401)
    await ended(rw_engine, tenant, 4, ended_age_s=600, carrier_ended_at=ago(600), billable_seconds=30)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        filled = [plivo.get(call_path(UUIDS[n])).respond(200, json=CDR) for n in (0, 1)]
        report = await reconcile(deps)
        assert [route.call_count for route in filled] == [1, 1]
        assert plivo.calls.call_count == 2
    assert report == ReconcileReport(lost=0, leaked=0, unclaimed=0, redeferred=0, cdr_filled=2)
    calls = await rows(rw_engine, tenant)
    billed = (60, "4000", datetime(2026, 9, 28, 4, 30, tzinfo=UTC))
    assert calls[UUIDS[0]] == ("ended", "callee_hangup", None, *billed)
    assert calls[UUIDS[1]] == ("rejected", "capacity", None, *billed)
    assert [calls[UUIDS[n]][3:5] for n in (2, 3, 4)] == [(None, None), (None, None), (30, None)]


async def test_cdr_lookup_leaves_live_and_unknown_calls_alone(pg, rw_engine, deps, tenant):
    for n in range(3):
        await ended(rw_engine, tenant, n, ended_age_s=600)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(call_path(UUIDS[0]), params={"status": "live"}).respond(200, json={"call_status": "in-progress"})
        plivo.get(call_path(UUIDS[0])).respond(404)
        plivo.get(call_path(UUIDS[1])).respond(404)
        plivo.get(call_path(UUIDS[2])).respond(500, text="oops")
        with capture_logs() as logs:
            report = await reconcile(deps)
        assert {call.request.method for call in plivo.calls} == {"GET"}
    assert report.cdr_filled == 0
    assert [row[3:] for row in (await rows(rw_engine, tenant)).values()] == [(None, None, None)] * 3
    [failed] = [log for log in logs if log["event"] == "reconciler_cdr_lookup_failed"]
    assert failed["carrier_call_id"] == UUIDS[2]


async def test_cdr_lookups_are_capped_per_tenant(pg, rw_engine, deps, tenant):
    for n in range(21):
        await ended(rw_engine, tenant, n, ended_age_s=600 + n)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(url__regex=r"/Call/[0-9a-f-]+/$").respond(200, json=CDR)
        assert (await reconcile(deps)).cdr_filled == 20
        assert plivo.calls.call_count == 20
        assert (await reconcile(deps)).cdr_filled == 1
        assert plivo.calls.call_count == 21
    assert {row[3] for row in (await rows(rw_engine, tenant)).values()} == {60}


async def test_reconciler_iterates_every_tenant_status(pg, rw_engine, deps):
    assert RECONCILER_STATUSES == ("active", "suspended", "frozen")
    await heartbeat(rw_engine, "local", cap=6)
    for status, number in (("suspended", "+919000000004"), ("frozen", "+919000000005")):
        seeded = await seed_inbound_tenant(rw_engine, KMS, slug=status, number=number, status=status)
        await with_slot(rw_engine, seeded, await call(rw_engine, seeded, 0, "answering", age_s=91))
        await outbound(rw_engine, seeded, "queued", not_before=ago(61))
        await outbound(rw_engine, seeded, "dialing_unknown", placed_at=ago(121))
    report = await reconcile(deps)
    assert (report.lost, report.dials_redeferred, report.dialing_resolved) == (2, 2, 2)
    assert set(slots(pg).values()) == {"unclaimed"}
    assert [status for *_, status in dial_jobs(pg)] == ["todo", "todo"]


async def test_reconciler_runs_as_a_registered_periodic_task(pg, rw_engine, tenant):
    periodic = jobs_app.periodic_registry.periodic_tasks[("reconciler", "")]
    assert (periodic.task.name, periodic.periodic_id, periodic.cron) == ("reconciler", "", "* * * * *")
    await with_slot(rw_engine, tenant, await call(rw_engine, tenant, 0, "answering", age_s=91))
    with jobs_app.replace_connector(procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn)):
        async with jobs_app.open_async(), open_job_deps(settings(pg), jobs_app) as deps:
            deferrer = PeriodicDeferrer(jobs_app.periodic_registry)
            await deferrer.defer_jobs(deferrer.get_previous_tasks(at=time.time()))
            with capture_logs() as logs:
                await deps.jobs.run_worker_async(
                    queues=["reconciler"], wait=False, install_signal_handlers=False, additional_context={"deps": deps}
                )
    found = [(name, status) for name, _, status in jobs(pg) if name != "webhooks_drain"]
    assert found == [("reconciler", "succeeded"), ("postcall", "todo")]
    [done] = [log for log in logs if log["event"] == "reconciled"]
    assert (done["lost"], done["leaked"], done["unclaimed"]) == (1, 0, 0)


async def test_cdr_candidate_with_an_empty_carrier_call_id_is_skipped(pg, rw_engine, deps, tenant):
    await insert_call(
        rw_engine,
        tenant.tenant_id,
        direction="inbound",
        status="ended",
        carrier_call_id="",
        phone_number_id=tenant.phone_number_id,
        engine_replica="local",
        created_at=ago(660),
        ended_reason="callee_hangup",
        ended_at=ago(600),
    )
    await ended(rw_engine, tenant, 0, ended_age_s=600)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        filled = plivo.get(call_path(UUIDS[0])).respond(200, json=CDR)
        assert (await reconcile(deps)).cdr_filled == 1
        assert filled.call_count == 1 and plivo.calls.call_count == 1


async def test_a_failing_branch_is_logged_and_the_rest_of_the_tick_runs(monkeypatch, pg, rw_engine, deps, tenant):
    lost = await with_slot(rw_engine, tenant, await call(rw_engine, tenant, 0, "answering", age_s=91))
    await ended(rw_engine, tenant, 1, ended_age_s=600)

    async def broken(deps: JobDeps, tenant_id: UUID) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(reconciler, "redefer_postcall", broken)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(call_path(UUIDS[1])).respond(200, json=CDR)
        with capture_logs() as logs:
            report = await reconcile(deps)
    assert report == ReconcileReport(lost=1, leaked=0, unclaimed=0, redeferred=0, cdr_filled=1)
    assert slots(pg) == {lost: "unclaimed"}
    [failed] = [log for log in logs if log["event"] == "reconciler_branch_failed"]
    assert (failed["branch"], failed["tenant_id"]) == ("redefer_postcall", str(tenant.tenant_id))


async def outbound(engine, tenant: SeededTenant, status: str, **columns: Any) -> UUID:
    values = {"phone_number_id": tenant.phone_number_id, "from_e164": "+919000000001", "to_e164": CALLEE}
    return await insert_call(engine, tenant.tenant_id, direction="outbound", status=status, **values | columns)


async def dialing(engine, tenant: SeededTenant, status: str, *, placed_age_s: float, n: int | None = 0) -> UUID:
    request = None if n is None else REQUESTS[n]
    call_id = await outbound(
        engine, tenant, status, placed_at=ago(placed_age_s), carrier_request_id=request, engine_replica="local"
    )
    return await with_slot(engine, tenant, call_id, "outbound")


def outbound_row(pg, call_id: UUID) -> tuple[Any, ...]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        found = conn.execute(
            "select status, ended_reason, ended_at, billable_seconds, carrier_cause_code, carrier_ended_at,"
            " post_call_status from app.calls where id = %s",
            (call_id,),
        ).fetchone()
    assert found is not None
    return found


def call_events(pg, call_id: UUID) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        query = "select type, payload from app.call_events where call_id = %s order by seq"
        return conn.execute(query, (call_id,)).fetchall()


def dial_jobs(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(
            "select args->>'call_id', queue_name, queueing_lock, status from procrastinate_jobs"
            " where task_name = 'dial' order by id"
        ).fetchall()


async def test_due_queued_intent_whose_job_was_lost_is_redeferred(pg, rw_engine, deps, tenant):
    assert DIAL_REDEFER_AFTER == timedelta(seconds=60)
    lost = await outbound(rw_engine, tenant, "queued", not_before=ago(61))
    await outbound(rw_engine, tenant, "queued", not_before=ago(30))
    await outbound(rw_engine, tenant, "queued", not_before=ago(-3600))
    await outbound(rw_engine, tenant, "blocked", not_before=ago(600), ended_reason="compliance_blocked")
    assert (await reconcile(deps)).dials_redeferred == 1
    assert (await reconcile(deps)).dials_redeferred == 1
    assert dial_jobs(pg) == [(str(lost), "dialer", f"dial:{lost}", "todo")]


async def test_redeferred_dial_places_the_call(pg, rw_engine, deps):
    await heartbeat(rw_engine, "local", cap=6)
    tenant = await seed_outbound_tenant(rw_engine, KMS)
    call_id = await queued_intent(rw_engine, tenant, not_before=FIXED_NOW - timedelta(days=3))
    assert (await reconcile(deps)).dials_redeferred == 1
    jobs = worker_app(pg.app_rw_dsn)
    with respx.mock(assert_all_called=False) as plivo:
        make_call = plivo.post(MAKE_CALL).respond(201, json={"request_uuid": REQUESTS[0]})
        async with jobs.open_async():
            dial_deps = job_deps(engine_settings(pg), rw_engine, clock=lambda: FIXED_NOW, http=deps.http, jobs=jobs)
            await jobs.run_worker_async(
                queues=["dialer"], wait=False, install_signal_handlers=False, additional_context={"deps": dial_deps}
            )
        assert make_call.call_count == 1 and plivo.calls.call_count == 1
        assert json.loads(make_call.calls.last.request.content)["to"] == CALLEE.removeprefix("+")
    assert outbound_row(pg, call_id)[0] == "dialing"
    assert dial_jobs(pg) == [(str(call_id), "dialer", f"dial:{call_id}", "succeeded")]


async def test_rescheduled_intent_dials_after_its_new_start(pg, rw_engine, deps, tenant):
    snapshot = {"outcome": "rescheduled", "reason_code": "outside_calling_window"}
    moved = await outbound(
        rw_engine, tenant, "queued", requested_at=ago(600), not_before=ago(-30), compliance_snapshot=snapshot
    )
    unscheduled = await outbound(rw_engine, tenant, "queued", requested_at=ago(61))
    assert (await reconcile(deps)).dials_redeferred == 1
    assert [call_id for call_id, *_ in dial_jobs(pg)] == [str(unscheduled)]
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(update(Call).where(Call.id == moved).values(not_before=ago(59)))
    assert (await reconcile(deps)).dials_redeferred == 1
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(update(Call).where(Call.id == moved).values(not_before=ago(61)))
    assert (await reconcile(deps)).dials_redeferred == 2
    assert [call_id for call_id, *_ in dial_jobs(pg)] == [str(unscheduled), str(moved)]


async def resolved_by_lookup(pg, rw_engine, deps, tenant, status: str) -> None:
    assert DIALING_RESOLVE_AFTER == timedelta(minutes=2)
    call_id = await dialing(rw_engine, tenant, status, placed_age_s=121)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        cdr = plivo.get(call_path(REQUESTS[0])).respond(200, json=UNANSWERED_CDR)
        report = await reconcile(deps)
        assert cdr.call_count == 1 and plivo.calls.call_count == 1
    assert report == ReconcileReport(dialing_resolved=1)
    assert outbound_row(pg, call_id) == ("not_connected", "other", UNANSWERED_AT, 0, "3000", UNANSWERED_AT, None)
    assert slots(pg) == {call_id: "not_connected"}
    assert call_events(pg, call_id) == [] and jobs(pg) == []


async def test_ambiguous_placement_is_resolved_by_lookup_and_its_slot_released(pg, rw_engine, deps, tenant):
    await resolved_by_lookup(pg, rw_engine, deps, tenant, "dialing_unknown")


async def test_dialing_row_with_a_lost_hangup_is_resolved_by_lookup(pg, rw_engine, deps, tenant):
    await resolved_by_lookup(pg, rw_engine, deps, tenant, "dialing")


async def test_dialing_row_still_live_waits(pg, rw_engine, deps, tenant):
    call_id = await dialing(rw_engine, tenant, "dialing", placed_age_s=121)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(call_path(REQUESTS[0]), params={"status": "live"}).respond(200, json={"call_status": "ringing"})
        plivo.get(call_path(REQUESTS[0])).respond(404)
        assert await reconcile(deps) == ReconcileReport()
        assert plivo.calls.call_count == 2
    assert outbound_row(pg, call_id) == ("dialing", None, None, None, None, None, None)
    assert slots(pg) == {call_id: None}


async def test_unknown_placement_fails_and_releases_its_slot(pg, rw_engine, deps, tenant):
    call_id = await dialing(rw_engine, tenant, "dialing_unknown", placed_age_s=121)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(call_path(REQUESTS[0])).respond(404)
        assert await reconcile(deps) == ReconcileReport(dialing_resolved=1)
        assert {call.request.method for call in plivo.calls} == {"GET"}
    assert outbound_row(pg, call_id)[:2] == ("failed", "failed_to_initiate")
    assert slots(pg) == {call_id: "not_connected"}
    assert call_events(pg, call_id) == [("placement_failed", {"error": "unknown to the carrier"})]


async def test_dialing_unknown_without_a_request_id_fails_without_redial(pg, rw_engine, deps, tenant):
    call_id = await dialing(rw_engine, tenant, "dialing_unknown", placed_age_s=121, n=None)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        assert await reconcile(deps) == ReconcileReport(dialing_resolved=1)
        assert plivo.calls.call_count == 0
    assert outbound_row(pg, call_id)[:2] == ("failed", "failed_to_initiate")
    assert slots(pg) == {call_id: "not_connected"}
    assert call_events(pg, call_id) == [("placement_unresolved", {"error": None})]
    assert jobs(pg) == []


async def test_dialing_row_crashed_before_send_is_aged_by_updated_at(pg, rw_engine, deps, tenant):
    crashed = await outbound(rw_engine, tenant, "dialing", updated_at=ago(121), engine_replica="local")
    fresh = await outbound(rw_engine, tenant, "dialing", updated_at=ago(110), engine_replica="local")
    for call_id in (crashed, fresh):
        await with_slot(rw_engine, tenant, call_id, "outbound")
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        assert await reconcile(deps) == ReconcileReport(dialing_resolved=1)
        assert plivo.calls.call_count == 0
    assert outbound_row(pg, crashed)[:2] == ("failed", "failed_to_initiate")
    assert outbound_row(pg, fresh)[0] == "dialing"
    assert slots(pg) == {crashed: "not_connected", fresh: None}
    assert call_events(pg, crashed) == [("placement_unresolved", {"error": None})]
    assert call_events(pg, fresh) == [] and jobs(pg) == []


async def test_fresh_dialing_rows_are_left_alone(pg, rw_engine, deps, tenant):
    fresh = [
        await dialing(rw_engine, tenant, "dialing", placed_age_s=110),
        await dialing(rw_engine, tenant, "dialing_unknown", placed_age_s=110, n=None),
    ]
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        assert await reconcile(deps) == ReconcileReport()
        assert plivo.calls.call_count == 0
    assert [outbound_row(pg, call_id)[0] for call_id in fresh] == ["dialing", "dialing_unknown"]
    assert slots(pg) == dict.fromkeys(fresh)


async def test_ringing_slot_survives_a_tick(pg, rw_engine, deps, tenant):
    call_id = await dialing(rw_engine, tenant, "dialing", placed_age_s=60)
    age_slot(pg, call_id, 60)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        assert await reconcile(deps) == ReconcileReport()
        assert plivo.calls.call_count == 0
    assert outbound_row(pg, call_id) == ("dialing", None, None, None, None, None, None)
    assert slots(pg) == {call_id: None}


async def test_dialing_lookups_are_capped_and_a_bad_lookup_does_not_block_the_rest(pg, rw_engine, deps, tenant):
    assert DIALING_LOOKUPS_PER_TENANT == 20
    await heartbeat(rw_engine, "local", cap=60)
    call_ids = [await dialing(rw_engine, tenant, "dialing", placed_age_s=600 - n, n=n) for n in range(21)]
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(call_path(REQUESTS[0])).respond(200, text="<html>bad gateway</html>")
        plivo.get(url__regex=r"/Call/[0-9a-f-]+/$").respond(200, json=UNANSWERED_CDR)
        with capture_logs() as logs:
            assert (await reconcile(deps)).dialing_resolved == 19
            assert plivo.calls.call_count == 20
            assert (await reconcile(deps)).dialing_resolved == 1
            assert plivo.calls.call_count == 22
    assert [outbound_row(pg, call_id)[0] for call_id in call_ids] == ["dialing"] + ["not_connected"] * 20
    failed = [log for log in logs if log["event"] == "reconciler_dialing_lookup_failed"]
    assert [log["carrier_request_id"] for log in failed] == [REQUESTS[0]] * 2


async def test_dialing_row_whose_lookup_keeps_failing_is_failed_after_24_h(pg, rw_engine, deps, tenant):
    assert DIALING_GIVE_UP_AFTER == timedelta(hours=24)
    stuck = await dialing(rw_engine, tenant, "dialing", placed_age_s=25 * 3600)
    young = await dialing(rw_engine, tenant, "dialing_unknown", placed_age_s=23 * 3600, n=1)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        lookups = plivo.get(url__regex=r"/Call/[0-9a-f-]+/$").respond(500, json={"error": "internal"})
        assert await reconcile(deps) == ReconcileReport(dialing_resolved=1)
        assert [call.request.url.path for call in lookups.calls] == [call_path(REQUESTS[1])]
    assert [outbound_row(pg, call_id)[:2] for call_id in (stuck, young)] == [
        ("failed", "failed_to_initiate"),
        ("dialing_unknown", None),
    ]
    assert slots(pg) == {stuck: "not_connected", young: None}
    assert call_events(pg, stuck) == [("placement_unresolved", {"error": "carrier lookup kept failing"})]


async def test_lost_branch_measures_outbound_from_the_answer(pg, rw_engine, deps, tenant):
    columns = {"created_at": ago(600), "carrier_call_id": UUIDS[0], "engine_replica": "local"}
    young = await outbound(rw_engine, tenant, "answering", answered_at=ago(10), **columns)
    lost = await outbound(
        rw_engine, tenant, "answering", answered_at=ago(91), **columns | {"carrier_call_id": UUIDS[1]}
    )
    for call_id in (young, lost):
        await with_slot(rw_engine, tenant, call_id, "outbound")
    assert await reconcile(deps) == ReconcileReport(lost=1)
    assert outbound_row(pg, young)[:2] == ("answering", None)
    assert outbound_row(pg, lost)[0:2] == ("ended", "lost")
    assert slots(pg) == {young: None, lost: "unclaimed"}


async def test_cdr_fill_reclassifies_a_mapped_code_as_carrier_error(pg, rw_engine, deps, tenant):
    anchored = await ended(rw_engine, tenant, 0, ended_age_s=600)
    normal = await ended(rw_engine, tenant, 1, ended_age_s=600)
    capacity = await ended(rw_engine, tenant, 2, ended_age_s=600, status="rejected")
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(call_path(UUIDS[0])).respond(200, json=CDR | {"hangup_cause_code": 4590})
        plivo.get(call_path(UUIDS[1])).respond(200, json=CDR)
        plivo.get(call_path(UUIDS[2])).respond(200, json=CDR | {"hangup_cause_code": 5030})
        with capture_logs() as logs:
            assert (await reconcile(deps)).cdr_filled == 3
    calls = await rows(rw_engine, tenant)
    assert calls[UUIDS[0]][:2] + calls[UUIDS[0]][4:5] == ("ended", "carrier_error", "4590")
    assert calls[UUIDS[1]][:2] + calls[UUIDS[1]][4:5] == ("ended", "callee_hangup", "4000")
    assert calls[UUIDS[2]][:2] + calls[UUIDS[2]][4:5] == ("rejected", "capacity", "5030")
    assert call_events(pg, anchored) == [("carrier_error", {"code": "4590", "detail": "anchoring"})]
    assert call_events(pg, normal) == [] and call_events(pg, capacity) == []
    [reclassified] = [log for log in logs if log["event"] == "ended_reason_reclassified"]
    assert (reclassified["call_id"], reclassified["code"]) == (str(anchored), "4590")


async def test_one_bad_cdr_does_not_block_the_tenant_batch(pg, rw_engine, deps, tenant):
    for n in range(3):
        await ended(rw_engine, tenant, n, ended_age_s=900 - n)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(call_path(UUIDS[0])).respond(200, text="<html>bad gateway</html>")
        plivo.get(url__regex=r"/Call/[0-9a-f-]+/$").respond(200, json=CDR)
        with capture_logs() as logs:
            assert (await reconcile(deps)).cdr_filled == 2
    calls = await rows(rw_engine, tenant)
    assert [calls[UUIDS[n]][3] for n in range(3)] == [None, 60, 60]
    [failed] = [log for log in logs if log["event"] == "reconciler_cdr_lookup_failed"]
    assert (failed["carrier_call_id"], failed["log_level"]) == (UUIDS[0], "warning")


async def web_call(pg, engine, tenant: SeededTenant, *, age_s: float) -> UUID:
    call_id = await insert_call(
        engine,
        tenant.tenant_id,
        direction="web",
        status="answering",
        is_test=True,
        engine_replica="local",
        created_at=ago(age_s),
        answered_at=ago(age_s),
    )
    await with_slot(engine, tenant, call_id, "web")
    age_slot(pg, call_id, age_s)
    return call_id


async def test_web_call_is_not_lost_before_330_s(pg, rw_engine, deps, tenant):
    assert WEB_UNCLAIMED_AFTER == timedelta(seconds=330) > timedelta(seconds=TEST_TTL_S)
    young = await web_call(pg, rw_engine, tenant, age_s=200)
    assert await reconcile(deps) == ReconcileReport()
    assert outbound_row(pg, young)[:2] == ("answering", None)
    assert slots(pg) == {young: None}
    assert jobs(pg) == []


async def test_web_call_is_lost_and_released_after_330_s(pg, rw_engine, deps, tenant):
    lost = await web_call(pg, rw_engine, tenant, age_s=331)
    young = await web_call(pg, rw_engine, tenant, age_s=320)
    assert await reconcile(deps) == ReconcileReport(lost=1)
    assert outbound_row(pg, lost)[:2] == ("ended", "lost")
    assert outbound_row(pg, young)[:2] == ("answering", None)
    assert slots(pg) == {lost: "unclaimed", young: None}
    assert jobs(pg) == [("postcall", str(lost), "todo")]


async def test_phone_call_still_lost_after_90_s(pg, rw_engine, deps, tenant):
    assert (LOST_AFTER, UNCLAIMED_AFTER) == (timedelta(seconds=90), timedelta(seconds=120))
    phone = await with_slot(rw_engine, tenant, await call(rw_engine, tenant, 0, "answering", age_s=91))
    unclaimed = await with_slot(rw_engine, tenant, await call(rw_engine, tenant, 1, "routing"))
    age_slot(pg, unclaimed, 121)
    web = await web_call(pg, rw_engine, tenant, age_s=121)
    assert await reconcile(deps) == ReconcileReport(lost=1, unclaimed=1)
    assert outbound_row(pg, phone)[:2] == ("ended", "lost")
    assert outbound_row(pg, unclaimed)[:2] == ("routing", None)
    assert outbound_row(pg, web)[:2] == ("answering", None)
    assert slots(pg) == {phone: "unclaimed", unclaimed: "unclaimed", web: None}
