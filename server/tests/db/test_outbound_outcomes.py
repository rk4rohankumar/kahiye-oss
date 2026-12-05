from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from factories import heartbeat, insert_call, insert_tenant, reserve
from psycopg import sql
from psycopg.rows import dict_row
from sqlalchemy import update

from kahiye.contracts import ComplianceSnapshot
from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call
from kahiye.outbound.outcomes import (
    CONCURRENCY_BACKOFF,
    add_event,
    block_call,
    fail_call,
    mark_not_connected,
    requeue_after_concurrency,
    reschedule_call,
)

NOW = datetime(2026, 10, 5, 4, 30, tzinfo=UTC)
SNAPSHOT = ComplianceSnapshot(purpose="service", recording=True, disclosure_template_version="sha256:" + "1" * 64)
CARRIER = {
    "carrier_request_id": "22222222-2222-4222-8222-222222222201",
    "carrier_call_id": "00000000-0000-4000-8000-000000000001",
    "placed_at": NOW,
    "engine_replica": "h1a",
    "carrier_cause_code": "5030",
    "carrier_ended_at": NOW,
    "billable_seconds": 0,
}
COLUMNS = ("status", "ended_reason", "ended_at", "not_before", "compliance_snapshot", "post_call_status", *CARRIER)


def row(pg, call_id: UUID) -> dict[str, Any]:
    query = sql.SQL("select {} from app.calls where id = %s").format(sql.SQL(", ").join(map(sql.Identifier, COLUMNS)))
    with psycopg.connect(pg.superuser_dsn) as conn, conn.cursor(row_factory=dict_row) as cursor:
        found = cursor.execute(query, (call_id,)).fetchone()
    assert found is not None
    return found


def events(pg, call_id: UUID) -> list[tuple[int, str, dict[str, Any]]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        query = "select seq, type, payload from app.call_events where call_id = %s order by seq"
        return [tuple(r) for r in conn.execute(query, (call_id,)).fetchall()]


def slots(pg, call_id: UUID) -> list[str | None]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        query = "select release_reason from app.engine_slots where call_id = %s order by reserved_at"
        return [reason for (reason,) in conn.execute(query, (call_id,)).fetchall()]


async def placed(rw_engine, tenant_id: UUID, status: str = "dialing") -> UUID:
    call_id = await insert_call(rw_engine, tenant_id, status=status, **CARRIER)
    assert await reserve(rw_engine, call_id, tenant_id, "outbound") == "h1a"
    return call_id


@pytest.fixture
async def tenant_id(rw_engine) -> UUID:
    await heartbeat(rw_engine, "h1a", cap=6)
    return (await insert_tenant(rw_engine, slug="acme")).tenant_id


async def test_block_sets_terminal_columns_and_one_event(pg, rw_engine, tenant_id):
    call_id = await insert_call(rw_engine, tenant_id, not_before=NOW)
    snapshot = SNAPSHOT.model_copy(update={"outcome": "blocked", "reason_code": "tenant_dnc"})
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert await block_call(conn, call_id=call_id, tenant_id=tenant_id, snapshot=snapshot, now=NOW)
    found = row(pg, call_id)
    assert (found["status"], found["ended_reason"], found["ended_at"]) == ("blocked", "compliance_blocked", NOW)
    assert found["compliance_snapshot"] == snapshot.model_dump(mode="json")
    assert found["post_call_status"] is None
    assert events(pg, call_id) == [(1, "compliance_blocked", {"reason_code": "tenant_dnc"})]


async def test_reschedule_keeps_the_intent_queued(pg, rw_engine, tenant_id):
    call_id = await insert_call(rw_engine, tenant_id, not_before=NOW)
    later = NOW + timedelta(hours=11)
    snapshot = SNAPSHOT.model_copy(update={"outcome": "rescheduled", "reason_code": "outside_calling_window"})
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert await reschedule_call(conn, call_id=call_id, not_before=later, snapshot=snapshot)
    found = row(pg, call_id)
    assert (found["status"], found["not_before"], found["ended_at"]) == ("queued", later, None)
    assert found["compliance_snapshot"] == snapshot.model_dump(mode="json")
    assert events(pg, call_id) == []


async def test_fail_releases_the_slot_not_connected(pg, rw_engine, tenant_id):
    call_id = await placed(rw_engine, tenant_id)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert await fail_call(
            conn,
            call_id=call_id,
            tenant_id=tenant_id,
            from_statuses=("dialing",),
            event="placement_failed",
            error="HTTP 503",
            now=NOW,
        )
    found = row(pg, call_id)
    assert (found["status"], found["ended_reason"], found["ended_at"]) == ("failed", "failed_to_initiate", NOW)
    assert found["post_call_status"] is None
    assert slots(pg, call_id) == ["not_connected"]
    assert events(pg, call_id) == [(1, "placement_failed", {"error": "HTTP 503"})]


@pytest.mark.parametrize("status", ["dialing", "dialing_unknown"])
async def test_not_connected_from_a_dialing_status(pg, rw_engine, tenant_id, status):
    call_id = await placed(rw_engine, tenant_id, status)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert await mark_not_connected(conn, call_id=call_id, ended_reason="busy", ended_at=NOW)
    found = row(pg, call_id)
    assert (found["status"], found["ended_reason"], found["ended_at"]) == ("not_connected", "busy", NOW)
    assert (found["post_call_status"], slots(pg, call_id), events(pg, call_id)) == (None, ["not_connected"], [])


@pytest.mark.parametrize("status", ["queued", "answering", "ended"])
async def test_not_connected_only_from_dialing_statuses(pg, rw_engine, tenant_id, status):
    call_id = await placed(rw_engine, tenant_id, status)
    before = row(pg, call_id)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert not await mark_not_connected(conn, call_id=call_id, ended_reason="busy", ended_at=NOW)
    assert (row(pg, call_id), slots(pg, call_id)) == (before, [None])


async def dial_again(rw_engine, call_id: UUID, tenant_id: UUID) -> None:
    async with tenant_tx(rw_engine, tenant_id) as conn:
        await conn.execute(update(Call).where(Call.id == call_id).values(status="dialing", **CARRIER))
    assert await reserve(rw_engine, call_id, tenant_id, "outbound") == "h1a"


async def test_concurrency_backoff_is_30_60_120_then_failed(pg, rw_engine, tenant_id):
    call_id = await insert_call(rw_engine, tenant_id)
    for attempt, backoff in enumerate(CONCURRENCY_BACKOFF, start=1):
        await dial_again(rw_engine, call_id, tenant_id)
        async with tenant_tx(rw_engine, tenant_id) as conn:
            assert await requeue_after_concurrency(conn, call_id=call_id, tenant_id=tenant_id, now=NOW) == "requeued"
        found = row(pg, call_id)
        assert (found["status"], found["not_before"]) == ("queued", NOW + backoff)
        assert [found[column] for column in CARRIER] == [None] * len(CARRIER)
        assert slots(pg, call_id) == ["not_connected"] * attempt
    await dial_again(rw_engine, call_id, tenant_id)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert await requeue_after_concurrency(conn, call_id=call_id, tenant_id=tenant_id, now=NOW) == "failed"
    found = row(pg, call_id)
    assert (found["status"], found["ended_reason"], found["post_call_status"]) == ("failed", "failed_to_initiate", None)
    assert slots(pg, call_id) == ["not_connected"] * 4
    ids = {"request_uuid": CARRIER["carrier_request_id"], "call_uuid": CARRIER["carrier_call_id"]}
    assert events(pg, call_id) == [
        (1, "carrier_concurrency_rejected", {"attempt": 1, **ids}),
        (2, "carrier_concurrency_rejected", {"attempt": 2, **ids}),
        (3, "carrier_concurrency_rejected", {"attempt": 3, **ids}),
        (4, "placement_failed", {"error": "carrier concurrency"}),
    ]


async def test_events_insert_after_the_last_seq(pg, rw_engine, tenant_id):
    call_id = await insert_call(rw_engine, tenant_id)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        for _ in range(3):
            await add_event(conn, call_id, tenant_id, "node_enter", {})
        await add_event(conn, call_id, tenant_id, "placement_unresolved", {"error": None})
    assert [(seq, type_) for seq, type_, _ in events(pg, call_id)][-1] == (4, "placement_unresolved")


@pytest.mark.parametrize("status", ["ended", "blocked", "failed", "not_connected"])
async def test_outcomes_never_touch_a_terminal_row(pg, rw_engine, tenant_id, status):
    call_id = await placed(rw_engine, tenant_id, status)
    before = row(pg, call_id)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert not await block_call(conn, call_id=call_id, tenant_id=tenant_id, snapshot=SNAPSHOT, now=NOW)
        assert not await reschedule_call(conn, call_id=call_id, not_before=NOW, snapshot=SNAPSHOT)
        assert not await fail_call(
            conn,
            call_id=call_id,
            tenant_id=tenant_id,
            from_statuses=("queued", "dialing", "dialing_unknown"),
            event="placement_failed",
            error=None,
            now=NOW,
        )
        assert not await mark_not_connected(conn, call_id=call_id, ended_reason="other", ended_at=NOW)
        assert await requeue_after_concurrency(conn, call_id=call_id, tenant_id=tenant_id, now=NOW) == "skipped"
    assert (row(pg, call_id), slots(pg, call_id), events(pg, call_id)) == (before, [None], [])
