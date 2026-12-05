from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from types import SimpleNamespace

import httpx
import psycopg
import pytest
import respx
from callee_world import PINNED_URL, configure_lookup, contacts, gate_on, lookup_client, upload
from engine_harness import CALL_UUID, CALLEE, FIXED_NOW, engine_settings, job_deps, queued_intent, seed_outbound_tenant
from factories import heartbeat, worker_app
from structlog.testing import capture_logs
from test_dial_gate import ACCEPTED, MAKE_CALL, REQUEST_UUID, dial, events, open_slots, row, scalars, snapshots

import kahiye.outbound.dial
from kahiye.jobs.deps import JobDeps
from kahiye.outbound.dial import defer_dial


def released(pg, call_id) -> list[str]:
    return scalars(pg, "select release_reason from app.engine_slots where call_id = %s order by reserved_at", call_id)


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    recorded: list[float] = []

    async def sleep(seconds: float) -> None:
        recorded.append(seconds)

    monkeypatch.setattr(kahiye.outbound.dial, "asyncio", SimpleNamespace(sleep=sleep))
    return recorded


@pytest.fixture
def make_call() -> Iterator[respx.Route]:
    with respx.mock(assert_all_called=False) as mock:
        yield mock.post(MAKE_CALL)


@pytest.fixture
async def deps(pg, rw_engine) -> AsyncIterator[JobDeps]:
    await heartbeat(rw_engine, "h1a", cap=6)
    async with httpx.AsyncClient() as http:
        yield job_deps(engine_settings(pg), rw_engine, clock=lambda: FIXED_NOW, http=http)


async def test_definite_failures_retry_three_times_then_fail_and_release_the_slot(
    pg, rw_engine, deps, make_call, waits
):
    make_call.respond(503, text="busy")
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "failed"
    assert (make_call.call_count, waits) == (4, [0.5, 1.0, 2.0])
    found = row(pg, call_id)
    assert (found["status"], found["ended_reason"], found["ended_at"]) == ("failed", "failed_to_initiate", FIXED_NOW)
    assert (released(pg, call_id), open_slots(pg, call_id)) == (["not_connected"], [])
    assert events(pg, call_id) == [("placement_failed", {"error": "Plivo API returned 503: busy"})]


async def test_definite_failure_then_success_places_once(pg, rw_engine, deps, make_call, waits):
    make_call.side_effect = [httpx.ConnectError("refused"), httpx.Response(201, json=ACCEPTED)]
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)
    with capture_logs() as logs:
        assert await dial(deps, tenant, call_id) == "placed"
    assert (make_call.call_count, waits) == (2, [0.5])
    found = row(pg, call_id)
    assert (found["status"], found["carrier_request_id"], found["placed_at"]) == ("dialing", REQUEST_UUID, FIXED_NOW)
    [placed] = [log for log in logs if log["event"] == "call_placed"]
    assert (placed["request_uuid"], placed["response_keys"]) == (REQUEST_UUID, ["api_id", "message", "request_uuid"])
    assert "answer_url" not in str(logs)


async def test_ambiguous_timeout_leaves_dialing_unknown_with_no_redial(pg, rw_engine, deps, make_call, waits):
    make_call.side_effect = httpx.ReadTimeout("timed out")
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "dialing_unknown"
    found = row(pg, call_id)
    assert (found["status"], found["placed_at"], found["carrier_request_id"]) == ("dialing_unknown", FIXED_NOW, None)
    assert (open_slots(pg, call_id), waits, events(pg, call_id)) == (["h1a"], [], [])
    assert await dial(deps, tenant, call_id) == "skipped"
    jobs = worker_app(pg.app_rw_dsn)
    async with jobs.open_async():
        await defer_dial(jobs, call_id=call_id, tenant_id=tenant.tenant_id)
        await jobs.run_worker_async(
            queues=["dialer"], wait=False, install_signal_handlers=False, additional_context={"deps": deps}
        )
    assert (make_call.call_count, row(pg, call_id)["status"]) == (1, "dialing_unknown")
    with psycopg.connect(pg.superuser_dsn) as conn:
        assert conn.execute("select status from procrastinate_jobs").fetchall() == [("succeeded",)]


async def test_gateway_timeout_is_ambiguous(pg, rw_engine, deps, make_call, waits):
    make_call.respond(504, text="gateway timeout")
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "dialing_unknown"
    assert (make_call.call_count, waits, row(pg, call_id)["status"]) == (1, [], "dialing_unknown")


async def test_201_without_a_request_uuid_never_redials(pg, rw_engine, deps, make_call, waits):
    make_call.respond(201, json={"api_id": "33333333-3333-4333-8333-333333333301", "message": "call fired"})
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "dialing_unknown"
    assert await dial(deps, tenant, call_id) == "skipped"
    found = row(pg, call_id)
    assert (found["status"], found["carrier_request_id"], make_call.call_count) == ("dialing_unknown", None, 1)


async def test_carrier_concurrency_requeues_with_backoff(pg, rw_engine, deps, make_call, waits):
    make_call.respond(429, text="too many requests")
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "requeued"
    found = row(pg, call_id)
    assert (found["status"], found["not_before"]) == ("queued", FIXED_NOW + timedelta(seconds=30))
    assert (found["carrier_request_id"], found["placed_at"], found["engine_replica"]) == (None, None, None)
    assert (released(pg, call_id), waits) == (["not_connected"], [])
    rejected = {"attempt": 1, "request_uuid": None, "call_uuid": None}
    assert events(pg, call_id) == [("carrier_concurrency_rejected", rejected)]
    assert await dial(deps, tenant, call_id) == "skipped"
    make_call.respond(201, json=ACCEPTED)
    assert await dial(deps, tenant, call_id, at=FIXED_NOW + timedelta(seconds=30)) == "placed"
    assert (row(pg, call_id)["status"], snapshots(pg, call_id), open_slots(pg, call_id)) == ("dialing", 1, ["h1a"])
    assert make_call.call_count == 2


async def test_answer_before_the_201_keeps_the_binding(pg, rw_engine, deps, make_call, waits):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)

    def answer_then_accept(request: httpx.Request) -> httpx.Response:
        with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
            su.execute(
                "update app.calls set status = 'answering', carrier_call_id = %s, answered_at = %s"
                " where id = %s and status in ('dialing', 'dialing_unknown')",
                (CALL_UUID, FIXED_NOW, call_id),
            )
        return httpx.Response(201, json=ACCEPTED)

    make_call.side_effect = answer_then_accept
    assert await dial(deps, tenant, call_id) == "placed"
    found = row(pg, call_id)
    assert (found["status"], found["carrier_request_id"], found["placed_at"]) == ("answering", REQUEST_UUID, FIXED_NOW)
    assert scalars(pg, "select carrier_call_id from app.calls where id = %s", call_id) == [CALL_UUID]


async def test_5030_hangup_before_the_201_leaves_the_requeued_row_clean(pg, rw_engine, deps, make_call, waits):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)

    def requeue_then_accept(request: httpx.Request) -> httpx.Response:
        with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
            su.execute(
                "update app.calls set status = 'queued', not_before = %s, carrier_request_id = null,"
                " carrier_call_id = null, placed_at = null, engine_replica = null"
                " where id = %s and status in ('dialing', 'dialing_unknown')",
                (FIXED_NOW + timedelta(seconds=30), call_id),
            )
        return httpx.Response(201, json=ACCEPTED)

    make_call.side_effect = requeue_then_accept
    assert await dial(deps, tenant, call_id) == "placed"
    found = row(pg, call_id)
    assert (found["status"], found["carrier_request_id"], found["placed_at"]) == ("queued", None, None)


async def test_dial_writes_the_callees_contact_id(pg, rw_engine, deps, make_call, waits):
    make_call.respond(201, json=ACCEPTED)
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    await gate_on(rw_engine, tenant.tenant_id)
    contact_id = await upload(rw_engine, tenant.tenant_id, CALLEE, external_id="E1", name="Asha Verma")
    call_id = await queued_intent(rw_engine, tenant)
    assert await dial(deps, tenant, call_id) == "placed"
    found = scalars(pg, "select contact_id from app.calls where id = %s", call_id)
    trace = scalars(pg, "select routing_trace from app.calls where id = %s", call_id)
    assert found == [contact_id]
    assert trace[0]["lookup"]["outcome"] == "not_configured"


async def test_dial_looks_up_with_retries(pg, rw_engine, deps, waits):
    tenant = await seed_outbound_tenant(rw_engine, deps.kms)
    await gate_on(rw_engine, tenant.tenant_id)
    await configure_lookup(rw_engine, tenant.tenant_id, deps.kms)
    deps.lookup = lookup_client(deps.http, deps.kms)
    call_id = await queued_intent(rw_engine, tenant)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(MAKE_CALL).respond(201, json=ACCEPTED)
        lookup = mock.post(PINNED_URL)
        lookup.side_effect = [httpx.Response(503), httpx.Response(200, json={"found": False})]
        assert await dial(deps, tenant, call_id) == "placed"
    assert lookup.call_count == 2
    [trace] = scalars(pg, "select routing_trace from app.calls where id = %s", call_id)
    assert (trace["lookup"]["outcome"], trace["lookup"]["attempt"]) == ("unmatched", 2)
    [placeholder] = await contacts(rw_engine, tenant.tenant_id)
    assert scalars(pg, "select contact_id from app.calls where id = %s", call_id) == [placeholder.id]
