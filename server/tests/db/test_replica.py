import asyncio
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import psycopg
import pytest
import respx
from engine_harness import SeededTenant, engine_client, engine_deps, engine_settings, seed_inbound_tenant
from factories import PLIVO_AUTH_ID, heartbeat, insert_call, reserve
from procrastinate.exceptions import ConnectorException
from sqlalchemy import select
from structlog.testing import capture_logs

from kahiye.core.db import create_engine, tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call, CallEvent
from kahiye.engine import replica
from kahiye.engine.replica import ELIGIBLE_S, HEARTBEAT_S, IMAGE_SHA, replica_running
from kahiye.telephony.plivo.applications import PLIVO_API_BASE

KMS = LocalKms(bytes(range(32)))
UUIDS = [f"00000000-0000-4000-8000-00000000000{n}" for n in (1, 2, 3)]


def call_path(call_uuid: str) -> str:
    return f"/v1/Account/{PLIVO_AUTH_ID}/Call/{call_uuid}/"


@pytest.fixture
async def deps(pg):
    async with engine_deps(engine_settings(pg)) as deps:
        yield deps


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    return await seed_inbound_tenant(rw_engine, KMS)


async def until(check: Callable[[], bool]) -> None:
    for _ in range(250):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("not true within 5 s")


def replica_row(pg) -> tuple[Any, ...]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        [row] = conn.execute(
            "select replica_id, env, host, az, state, cap, image_sha, started_at, heartbeat_at"
            " from app.engine_replicas where replica_id = 'local'"
        ).fetchall()
    return row


def slots(pg) -> dict[Any, tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        rows = conn.execute("select call_id, release_reason, released_at from app.engine_slots").fetchall()
    return {call_id: (reason, released_at) for call_id, reason, released_at in rows}


def jobs(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute("select task_name, args->>'call_id' from procrastinate_jobs order by id").fetchall()


async def calls(engine, tenant: SeededTenant) -> dict[Any, tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        rows = await conn.execute(select(Call.carrier_call_id, Call.status, Call.ended_reason, Call.post_call_status))
        return {row[0]: tuple(row[1:]) for row in rows}


async def ended_events(engine, tenant: SeededTenant) -> list[tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        rows = await conn.execute(select(CallEvent.type, CallEvent.payload).order_by(CallEvent.created_at))
        return [tuple(row) for row in rows]


async def call_with_slot(engine, tenant: SeededTenant, carrier_call_id: str, status: str) -> Any:
    call_id = await insert_call(
        engine,
        tenant.tenant_id,
        direction="inbound",
        status=status,
        carrier_call_id=carrier_call_id,
        phone_number_id=tenant.phone_number_id,
        engine_replica="local",
    )
    assert await reserve(engine, call_id, tenant.tenant_id, "inbound") == "local"
    return call_id


def live_at_plivo(plivo: respx.MockRouter, call_uuid: str) -> respx.Route:
    plivo.get(call_path(call_uuid), params={"status": "live"}).respond(200, json={"call_status": "in-progress"})
    plivo.get(call_path(call_uuid)).respond(404)
    return plivo.delete(call_path(call_uuid)).respond(204)


async def test_heartbeat_registers_host_az_cap_and_image_sha(pg, deps):
    assert (IMAGE_SHA, HEARTBEAT_S, ELIGIBLE_S) == ("dev", 5.0, 15.0)
    assert deps.replica.last_ok is None
    await replica.heartbeat(deps)
    assert replica_row(pg)[:7] == ("local", "test", "localhost", "local", "starting", 6, "dev")
    assert deps.replica.last_ok is not None


async def test_replica_is_not_eligible_before_its_first_ready_heartbeat(rw_engine, deps, tenant):
    await replica.heartbeat(deps)
    assert await reserve(rw_engine, new_id(), tenant.tenant_id, "inbound") is None
    deps.replica.state = "ready"
    await replica.heartbeat(deps)
    assert await reserve(rw_engine, new_id(), tenant.tenant_id, "inbound") == "local"


async def test_ready_is_503_while_starting_and_200_once_ready(deps):
    async with engine_client(deps) as client:
        response = await client.get("/ready")
        assert (response.status_code, response.json()) == (
            503,
            {"status": "unavailable", "replica": "local", "state": "starting"},
        )
        async with replica_running(deps):
            await until(lambda: deps.replica.state == "ready")
            response = await client.get("/ready")
            assert (response.status_code, response.json()) == (
                200,
                {"status": "ok", "replica": "local", "state": "ready"},
            )


async def test_ready_turns_503_when_heartbeats_stop_succeeding(pg, deps):
    deps.replica.state = "ready"
    await replica.heartbeat(deps)
    last_ok = deps.replica.last_ok
    closed = create_engine("postgresql://app_rw:unused@127.0.0.1:9/kahiye")
    failing = replace(deps, db=closed)
    with capture_logs() as logs:
        await replica.heartbeat(failing)
    await closed.dispose()
    assert [log["event"] for log in logs] == ["replica_heartbeat_failed"]
    assert deps.replica.last_ok == last_ok
    async with engine_client(deps) as client:
        assert (await client.get("/ready")).status_code == 200
        deps.replica.last_ok = time.monotonic() - ELIGIBLE_S
        response = await client.get("/ready")
    assert (response.status_code, response.json()["state"]) == (503, "ready")


async def test_restarted_replica_releases_every_slot_it_held_before_ready(pg, rw_engine, deps, tenant):
    await heartbeat(rw_engine, "local", cap=6)
    in_progress = await call_with_slot(rw_engine, tenant, UUIDS[0], "in_progress")
    answering = await call_with_slot(rw_engine, tenant, UUIDS[1], "answering")
    ended = await call_with_slot(rw_engine, tenant, UUIDS[2], "ended")
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        hangups = [live_at_plivo(plivo, uuid) for uuid in UUIDS[:2]]
        async with replica_running(deps):
            await until(lambda: deps.replica.state == "ready")
            await until(lambda: replica_row(pg)[4] == "ready")
            ready = replica_row(pg)
    assert [route.call_count for route in hangups] == [1, 1]
    assert await calls(rw_engine, tenant) == {
        UUIDS[0]: ("ended", "engine_crash", "pending"),
        UUIDS[1]: ("ended", "engine_crash", "pending"),
        UUIDS[2]: ("ended", None, None),
    }
    assert (
        await ended_events(rw_engine, tenant)
        == [("call_ended", {"ended_reason": "engine_crash", "source": "replica_startup"})] * 2
    )
    assert sorted(jobs(pg)) == sorted([("postcall", str(in_progress)), ("postcall", str(answering))])
    released = slots(pg)
    assert {reason for reason, _ in released.values()} == {"replica_restart"}
    assert set(released) == {in_progress, answering, ended}
    started_at, ready_at = ready[7], ready[8]
    assert ready[4] == "ready"
    assert all(started_at <= at <= ready_at for _, at in released.values())
    assert replica_row(pg)[4] == "stopped" and deps.replica.state == "stopped"


async def test_startup_release_hangs_up_when_the_lookup_fails(pg, rw_engine, deps, tenant):
    await heartbeat(rw_engine, "local", cap=6)
    await call_with_slot(rw_engine, tenant, UUIDS[0], "in_progress")
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(call_path(UUIDS[0])).respond(500, text="oops")
        hangup = plivo.delete(call_path(UUIDS[0])).respond(204)
        with capture_logs() as logs:
            assert await replica.release_previous_slots(deps) == 1
    assert hangup.call_count == 1
    assert await calls(rw_engine, tenant) == {UUIDS[0]: ("ended", "engine_crash", "pending")}
    assert "replica_restart_lookup_failed" in [log["event"] for log in logs]


async def test_startup_release_skips_the_hangup_of_a_call_plivo_has_ended(pg, rw_engine, deps, tenant):
    await heartbeat(rw_engine, "local", cap=6)
    await call_with_slot(rw_engine, tenant, UUIDS[0], "in_progress")
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(call_path(UUIDS[0])).respond(200, json={"billed_duration": 60, "hangup_cause_code": 4000})
        assert await replica.release_previous_slots(deps) == 1
        assert [call.request.method for call in plivo.calls] == ["GET"]
    assert await calls(rw_engine, tenant) == {UUIDS[0]: ("ended", "engine_crash", "pending")}
    assert [reason for reason, _ in slots(pg).values()] == ["replica_restart"]


async def test_startup_release_retries_until_the_database_answers(monkeypatch, deps):
    steps = []
    real_heartbeat = replica.heartbeat

    async def flaky_heartbeat(deps_: Any) -> bool:
        steps.append(("heartbeat", deps_.replica.state))
        return len(steps) > 1 and await real_heartbeat(deps_)

    async def flaky_release(deps_: Any) -> int:
        steps.append(("release", deps_.replica.state))
        if steps.count(("release", "starting")) == 1:
            raise OSError("connection refused")
        return 0

    monkeypatch.setattr(replica, "heartbeat", flaky_heartbeat)
    monkeypatch.setattr(replica, "release_previous_slots", flaky_release)
    monkeypatch.setattr(replica, "HEARTBEAT_S", 0.05)
    async with replica_running(deps):
        await until(lambda: deps.replica.state == "ready")
    assert steps[:5] == [
        ("heartbeat", "starting"),
        ("heartbeat", "starting"),
        ("release", "starting"),
        ("heartbeat", "starting"),
        ("release", "starting"),
    ]


async def test_startup_release_retries_after_an_unexpected_error(monkeypatch, deps):
    attempts: list[str] = []

    async def failing_release(deps_: Any) -> int:
        attempts.append(deps_.replica.state)
        if len(attempts) == 1:
            raise ConnectorException("pool closed")
        return 0

    monkeypatch.setattr(replica, "release_previous_slots", failing_release)
    monkeypatch.setattr(replica, "HEARTBEAT_S", 0.05)
    with capture_logs() as logs:
        async with replica_running(deps):
            await until(lambda: deps.replica.state == "ready")
    assert attempts == ["starting", "starting"]
    failed = [log["error"] for log in logs if log["event"] == "replica_release_failed"]
    assert failed == ["ConnectorException('pool closed')"]


async def test_heartbeat_survives_an_unexpected_error(deps):
    class Broken:
        def begin(self) -> None:
            raise RuntimeError("boom")

    with capture_logs() as logs:
        assert await replica.heartbeat(replace(deps, db=Broken())) is False
    assert [(log["event"], log["error"]) for log in logs] == [("replica_heartbeat_failed", "RuntimeError('boom')")]
    assert deps.replica.last_ok is None


async def test_replica_restart_finalises_a_web_call_without_carrier_lookup(monkeypatch, pg, rw_engine, deps, tenant):
    await heartbeat(rw_engine, "local", cap=6)
    carrier: list[str] = []

    async def no_carrier(*args: Any) -> None:
        carrier.append(repr(args))
        raise AssertionError("a browser call must never reach the carrier")

    monkeypatch.setattr(deps.adapter, "lookup_call", no_carrier)
    monkeypatch.setattr(deps.adapter, "hangup", no_carrier)
    call_id = await insert_call(
        rw_engine, tenant.tenant_id, direction="web", status="in_progress", is_test=True, engine_replica="local"
    )
    assert await reserve(rw_engine, call_id, tenant.tenant_id, "web") == "local"
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        assert await replica.release_previous_slots(deps) == 1
        assert plivo.calls.call_count == 0
    assert carrier == []
    assert await calls(rw_engine, tenant) == {None: ("ended", "engine_crash", "pending")}
    assert [reason for reason, _ in slots(pg).values()] == ["replica_restart"]
    assert jobs(pg) == [("postcall", str(call_id))]
