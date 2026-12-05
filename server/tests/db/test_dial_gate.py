import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import httpx
import psycopg
import pytest
import respx
from callee_world import contacts, gate_on
from engine_harness import (
    CALLEE,
    FIXED_NOW,
    VOICE_BASE,
    SeededTenant,
    engine_settings,
    job_deps,
    queued_intent,
    seed_outbound_tenant,
)
from factories import PLIVO_AUTH_ID, add_platform_dnc, add_tenant_dnc, heartbeat, reserve, worker_app
from psycopg import sql
from psycopg.rows import dict_row

from kahiye.contracts import HoursWindow
from kahiye.core.ids import new_id
from kahiye.core.platform_settings import set_platform_setting
from kahiye.core.tokens import verify_token
from kahiye.jobs.deps import JobDeps
from kahiye.outbound.dial import defer_dial, dial_call
from kahiye.telephony.plivo.adapter import PlivoAdapter

MAKE_CALL = f"https://api.plivo.com/v1/Account/{PLIVO_AUTH_ID}/Call/"
REQUEST_UUID = "22222222-2222-4222-8222-222222222201"
ACCEPTED = {"api_id": "33333333-3333-4333-8333-333333333301", "message": "call fired", "request_uuid": REQUEST_UUID}
SERVICE_WINDOW = HoursWindow(days=["mon", "tue", "wed", "thu", "fri", "sat", "sun"], start="09:00", end="21:00")
COLUMNS = (
    "status",
    "ended_reason",
    "ended_at",
    "not_before",
    "compliance_snapshot",
    "routing_trace",
    "agent_version_id",
    "persona_version_id",
    "engine_replica",
    "carrier_request_id",
    "placed_at",
)


def row(pg, call_id: UUID) -> dict[str, Any]:
    query = sql.SQL("select {} from app.calls where id = %s").format(sql.SQL(", ").join(map(sql.Identifier, COLUMNS)))
    with psycopg.connect(pg.superuser_dsn) as conn, conn.cursor(row_factory=dict_row) as cursor:
        found = cursor.execute(query, (call_id,)).fetchone()
    assert found is not None
    return found


def scalars(pg, query: LiteralString, call_id: UUID) -> list[Any]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return [value for (value,) in conn.execute(query, (call_id,)).fetchall()]


def events(pg, call_id: UUID) -> list[tuple[str, dict[str, Any]]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        query = "select type, payload from app.call_events where call_id = %s order by seq"
        return [tuple(r) for r in conn.execute(query, (call_id,)).fetchall()]


def open_slots(pg, call_id: UUID) -> list[str]:
    return scalars(pg, "select replica_id from app.engine_slots where call_id = %s and released_at is null", call_id)


def snapshots(pg, call_id: UUID) -> int:
    return len(scalars(pg, "select config_hash from app.call_snapshots where call_id = %s", call_id))


@pytest.fixture
def make_call() -> Iterator[respx.Route]:
    with respx.mock(assert_all_called=False) as mock:
        yield mock.post(MAKE_CALL).respond(201, json=ACCEPTED)


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


@pytest.fixture
async def deps(pg, rw_engine, http) -> JobDeps:
    await heartbeat(rw_engine, "h1a", cap=6)
    return job_deps(engine_settings(pg), rw_engine, clock=lambda: FIXED_NOW, http=http)


async def dial(deps: JobDeps, tenant: SeededTenant, call_id: UUID, *, at: datetime | None = None) -> str:
    if at is not None:
        deps.clock = lambda: at
    return await dial_call(deps, PlivoAdapter(deps.http), call_id=call_id, tenant_id=tenant.tenant_id)


def assert_blocked(pg, call_id: UUID, reason: str) -> None:
    found = row(pg, call_id)
    assert (found["status"], found["ended_reason"], found["ended_at"]) == ("blocked", "compliance_blocked", FIXED_NOW)
    assert (found["compliance_snapshot"]["outcome"], found["compliance_snapshot"]["reason_code"]) == ("blocked", reason)
    assert events(pg, call_id) == [("compliance_blocked", {"reason_code": reason})]
    assert (open_slots(pg, call_id), snapshots(pg, call_id), found["engine_replica"]) == ([], 0, None)


async def test_tenant_dnc_callee_is_blocked_without_a_make_call(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    await add_tenant_dnc(rw_engine, tenant.tenant_id, CALLEE)
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "blocked"
    assert_blocked(pg, call_id, "tenant_dnc")
    assert make_call.call_count == 0


async def test_a_gated_away_dial_writes_no_contacts(pg, rw_engine, deps, make_call):
    """Contacts are written only once the compliance gate allows the dial (§6.3 step 2)."""
    tenant = await seed_outbound_tenant(rw_engine, deps.kms, windows=[SERVICE_WINDOW])
    await gate_on(rw_engine, tenant.tenant_id)
    late = datetime.fromisoformat("2026-10-05T22:00:00+05:30")
    assert await dial(deps, tenant, await queued_intent(rw_engine, tenant), at=late) == "rescheduled"
    assert await contacts(rw_engine, tenant.tenant_id) == []
    await add_tenant_dnc(rw_engine, tenant.tenant_id, CALLEE)
    assert await dial(deps, tenant, await queued_intent(rw_engine, tenant)) == "blocked"
    assert await contacts(rw_engine, tenant.tenant_id) == []
    assert make_call.call_count == 0


async def test_an_allowed_dial_stores_the_callee(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    await gate_on(rw_engine, tenant.tenant_id)
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "placed"
    [placeholder] = await contacts(rw_engine, tenant.tenant_id)
    assert (placeholder.phone_e164, placeholder.source) == (CALLEE, "unknown")
    assert scalars(pg, "select contact_id from app.calls where id = %s", call_id) == [placeholder.id]


async def test_platform_dnc_blocks_a_dial_for_every_tenant(pg, rw_engine, deps, make_call):
    demo = await seed_outbound_tenant(rw_engine, deps.kms)
    acme = await seed_outbound_tenant(rw_engine, deps.kms, slug="acme", number="+919000000003")
    await add_platform_dnc(rw_engine, CALLEE)
    calls = [await queued_intent(rw_engine, demo), await queued_intent(rw_engine, acme, number="+919000000003")]
    assert [await dial(deps, demo, calls[0]), await dial(deps, acme, calls[1])] == ["blocked", "blocked"]
    for call_id in calls:
        assert_blocked(pg, call_id, "platform_dnc")
    assert make_call.call_count == 0


async def test_platform_dnc_disabled_lets_the_call_through(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    await add_platform_dnc(rw_engine, CALLEE)
    await set_platform_setting(rw_engine, "platform_dnc_enabled", False, updated_by="test")
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "placed"
    assert make_call.call_count == 1


async def test_undeclared_caller_id_after_the_enforce_date_is_blocked(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms, a2p_status="draft")
    call_id = await queued_intent(rw_engine, tenant)
    enforced = datetime.fromisoformat("2026-11-17T00:00:00+05:30")
    assert await dial(deps, tenant, call_id, at=enforced) == "blocked"
    found = row(pg, call_id)
    assert (found["status"], found["ended_reason"], found["ended_at"]) == ("blocked", "compliance_blocked", enforced)
    assert found["compliance_snapshot"]["reason_code"] == "a2p_undeclared"
    assert events(pg, call_id) == [("compliance_blocked", {"reason_code": "a2p_undeclared"})]
    assert make_call.call_count == 0


async def test_undeclared_caller_id_before_the_enforce_date_dials_with_a_warning(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms, a2p_status="draft")
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "placed"
    snapshot = row(pg, call_id)["compliance_snapshot"]
    assert (snapshot["outcome"], snapshot["reason_code"], snapshot["warnings"]) == ("allowed", None, ["a2p_undeclared"])
    assert make_call.call_count == 1


async def test_out_of_window_request_moves_not_before_to_the_next_window_start(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms, windows=[SERVICE_WINDOW])
    call_id = await queued_intent(rw_engine, tenant)
    late = datetime.fromisoformat("2026-10-05T22:00:00+05:30")
    assert await dial(deps, tenant, call_id, at=late) == "rescheduled"
    found = row(pg, call_id)
    assert (found["status"], found["ended_at"]) == ("queued", None)
    assert found["not_before"] == datetime.fromisoformat("2026-10-06T09:00:00+05:30")
    snapshot = found["compliance_snapshot"]
    assert (snapshot["outcome"], snapshot["reason_code"]) == ("rescheduled", "outside_calling_window")
    assert (open_slots(pg, call_id), snapshots(pg, call_id), events(pg, call_id)) == ([], 0, [])
    assert make_call.call_count == 0


async def test_no_engine_slot_moves_not_before_by_30_s(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    await heartbeat(rw_engine, "h1a", cap=2)
    assert await reserve(rw_engine, new_id(), tenant.tenant_id, "outbound") == "h1a"
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "rescheduled"
    found = row(pg, call_id)
    assert (found["status"], found["not_before"]) == ("queued", FIXED_NOW + timedelta(seconds=30))
    snapshot = found["compliance_snapshot"]
    assert (snapshot["outcome"], snapshot["reason_code"]) == ("rescheduled", "no_engine_slot")
    assert (open_slots(pg, call_id), snapshots(pg, call_id), found["agent_version_id"]) == ([], 0, None)
    assert make_call.call_count == 0


async def test_suspended_tenant_is_blocked(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms, status="suspended")
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "blocked"
    assert_blocked(pg, call_id, "tenant_not_active")
    assert make_call.call_count == 0


async def test_promotional_agent_is_blocked(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms, purpose="promotional")
    version_id = new_id()
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        su.execute(
            "insert into app.agent_versions (id, tenant_id, agent_id, version_no, config, config_hash)"
            " select %s, tenant_id, agent_id, 2, jsonb_set(config, '{purpose}', '\"promotional\"'), config_hash"
            " from app.agent_versions where id = %s",
            (version_id, tenant.agent_version_id),
        )
        su.execute("update app.agents set current_version_id = %s where tenant_id = %s", (version_id, tenant.tenant_id))
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "blocked"
    assert_blocked(pg, call_id, "promotional_unconsented")
    assert row(pg, call_id)["compliance_snapshot"]["purpose"] == "promotional"
    assert make_call.call_count == 0


async def test_missing_calling_policy_is_blocked(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms, windows=None)
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "blocked"
    assert_blocked(pg, call_id, "no_calling_policy")
    assert make_call.call_count == 0


async def test_allowed_call_is_pinned_before_make_call(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)
    in_flight: list[dict[str, Any]] = []

    def accept(request: httpx.Request) -> httpx.Response:
        in_flight.append(row(pg, call_id) | {"snapshots": snapshots(pg, call_id), "slots": open_slots(pg, call_id)})
        return httpx.Response(201, json=ACCEPTED)

    make_call.side_effect = accept
    assert await dial(deps, tenant, call_id) == "placed"
    [pinned] = in_flight
    assert (pinned["status"], pinned["engine_replica"], pinned["slots"], pinned["snapshots"]) == (
        "dialing",
        "h1a",
        ["h1a"],
        1,
    )
    assert (pinned["agent_version_id"], pinned["persona_version_id"]) == (
        tenant.agent_version_id,
        tenant.persona_version_id,
    )
    assert pinned["routing_trace"]["chosen"]["source"] == "tenant_default"
    assert (pinned["compliance_snapshot"]["outcome"], pinned["compliance_snapshot"]["warnings"]) == ("allowed", [])
    assert (pinned["carrier_request_id"], pinned["placed_at"]) == (None, None)
    request = make_call.calls.last.request
    body = json.loads(request.content)
    token = body["answer_url"].removeprefix(f"{VOICE_BASE}/plivo/answer/outbound/")
    assert len(token) == 77
    assert body == {
        "from": "919000000001",
        "to": "919000000002",
        "answer_url": f"{VOICE_BASE}/plivo/answer/outbound/{token}",
        "answer_method": "POST",
        "hangup_url": f"{VOICE_BASE}/plivo/hangup/{token}",
        "hangup_method": "POST",
        "ring_timeout": 30,
        "time_limit": 660,
    }
    assert request.headers["authorization"].startswith("Basic ")
    claims = verify_token(deps.settings, token, purpose="callback", now=FIXED_NOW.timestamp())
    assert (claims.call_id, claims.tenant_id) == (call_id, tenant.tenant_id)
    assert claims.exp == int(FIXED_NOW.timestamp()) + 1590
    placed = row(pg, call_id)
    assert (placed["status"], placed["carrier_request_id"], placed["placed_at"]) == ("dialing", REQUEST_UUID, FIXED_NOW)
    assert events(pg, call_id) == []


@pytest.mark.parametrize(
    "columns",
    [{"status": "dialing"}, {"status": "blocked"}, {"not_before": FIXED_NOW + timedelta(seconds=1)}],
    ids=["dialing", "blocked", "not-due"],
)
async def test_dial_skips_a_row_that_is_not_queued_or_not_due(pg, rw_engine, deps, make_call, columns):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant, **columns)
    before = row(pg, call_id)
    assert await dial(deps, tenant, call_id) == "skipped"
    assert (row(pg, call_id), snapshots(pg, call_id), make_call.call_count) == (before, 0, 0)


async def test_concurrent_dial_jobs_place_once(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)
    results = await asyncio.gather(dial(deps, tenant, call_id), dial(deps, tenant, call_id))
    assert sorted(results) == ["placed", "skipped"]
    assert (make_call.call_count, snapshots(pg, call_id), open_slots(pg, call_id)) == (1, 1, ["h1a"])


async def test_prepare_refused_fails_the_intent(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        su.execute("update app.agents set current_version_id = null where tenant_id = %s", (tenant.tenant_id,))
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "failed"
    found = row(pg, call_id)
    assert (found["status"], found["ended_reason"], found["ended_at"]) == ("failed", "failed_to_initiate", FIXED_NOW)
    message = f"tenant {tenant.tenant_id} has no published default agent"
    assert events(pg, call_id) == [("placement_failed", {"error": message})]
    assert make_call.call_count == 0


async def test_dial_task_runs_from_a_worker(pg, rw_engine, deps, make_call):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)
    jobs = worker_app(pg.app_rw_dsn)
    async with jobs.open_async():
        await defer_dial(jobs, call_id=call_id, tenant_id=tenant.tenant_id)
        await defer_dial(jobs, call_id=call_id, tenant_id=tenant.tenant_id)
        with psycopg.connect(pg.superuser_dsn) as conn:
            [(queue, lock, args)] = conn.execute(
                "select queue_name, queueing_lock, args from procrastinate_jobs"
            ).fetchall()
        assert (queue, lock, args) == (
            "dialer",
            f"dial:{call_id}",
            {"call_id": str(call_id), "tenant_id": str(tenant.tenant_id)},
        )
        await jobs.run_worker_async(
            queues=["dialer"], wait=False, install_signal_handlers=False, additional_context={"deps": deps}
        )
    assert (row(pg, call_id)["status"], row(pg, call_id)["carrier_request_id"]) == ("dialing", REQUEST_UUID)
    assert make_call.call_count == 1
    with psycopg.connect(pg.superuser_dsn) as conn:
        assert conn.execute("select status, attempts from procrastinate_jobs").fetchall() == [("succeeded", 1)]
