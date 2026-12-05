import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import procrastinate
import psycopg
import pytest
from factories import heartbeat, insert_call, insert_tenant, reserve
from sqlalchemy import insert, select

from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import Call, CallEvent, Contact
from kahiye.jobs import app as jobs_app
from kahiye.postcall import finalise_call, finish_call


@pytest.fixture
async def jobs(pg):
    app = jobs_app.with_connector(procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn))
    async with app.open_async():
        yield app


async def live_call(engine, status: str = "in_progress", **columns: Any) -> tuple[UUID, UUID]:
    tenant = await insert_tenant(engine, slug="acme")
    call_id = await insert_call(engine, tenant.tenant_id, direction="inbound", status=status, **columns)
    return tenant.tenant_id, call_id


async def call_row(engine, tenant_id: UUID, call_id: UUID):
    async with tenant_tx(engine, tenant_id) as conn:
        return (await conn.execute(select(Call).where(Call.id == call_id))).one()


async def events(engine, tenant_id: UUID, call_id: UUID) -> list[tuple[Any, ...]]:
    async with tenant_tx(engine, tenant_id) as conn:
        rows = await conn.execute(
            select(CallEvent.seq, CallEvent.type, CallEvent.payload)
            .where(CallEvent.call_id == call_id)
            .order_by(CallEvent.seq)
        )
        return [tuple(row) for row in rows]


def postcall_jobs(pg) -> list[tuple]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(
            "select task_name, queue_name, queueing_lock, args, status from procrastinate_jobs order by id"
        ).fetchall()


async def test_concurrent_finalisers_win_exactly_once(rw_engine):
    tenant_id, call_id = await live_call(rw_engine)
    updated, release = asyncio.Event(), asyncio.Event()

    async def engine_finaliser() -> bool:
        async with tenant_tx(rw_engine, tenant_id) as conn:
            won = await finalise_call(conn, call_id=call_id, ended_reason="goals_met", source="engine")
            updated.set()
            await release.wait()
            return won

    async def webhook_finaliser() -> bool:
        await updated.wait()
        async with tenant_tx(rw_engine, tenant_id) as conn:
            return await finalise_call(conn, call_id=call_id, ended_reason="callee_hangup", source="hangup_webhook")

    first, second = asyncio.create_task(engine_finaliser()), asyncio.create_task(webhook_finaliser())
    await updated.wait()
    await asyncio.sleep(0.2)
    assert not second.done()
    release.set()
    assert await asyncio.gather(first, second) == [True, False]
    row = await call_row(rw_engine, tenant_id, call_id)
    assert (row.status, row.ended_reason, row.post_call_status) == ("ended", "goals_met", "pending")
    assert row.ended_at is not None
    assert await events(rw_engine, tenant_id, call_id) == [
        (1, "call_ended", {"ended_reason": "goals_met", "source": "engine"})
    ]


@pytest.mark.parametrize("status", ["ended", "rejected"])
async def test_finalise_is_a_noop_on_a_terminal_row(rw_engine, status):
    tenant_id, call_id = await live_call(rw_engine, status, ended_reason="capacity", latency={"answer_webhook_ms": 5})
    async with tenant_tx(rw_engine, tenant_id) as conn:
        won = await finalise_call(
            conn, call_id=call_id, ended_reason="lost", source="reconciler", latency={"ttfa_ms": 1}
        )
    assert won is False
    row = await call_row(rw_engine, tenant_id, call_id)
    assert (row.status, row.ended_reason, row.latency, row.post_call_status) == (
        status,
        "capacity",
        {"answer_webhook_ms": 5},
        None,
    )
    assert await events(rw_engine, tenant_id, call_id) == []


async def test_finalise_merges_latency_and_usage(rw_engine):
    tenant_id, call_id = await live_call(rw_engine, "answering", latency={"answer_webhook_ms": 320})
    ended_at = datetime(2026, 9, 28, 10, 2, tzinfo=UTC)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert await finalise_call(
            conn,
            call_id=call_id,
            ended_reason="callee_hangup",
            source="engine",
            ended_at=ended_at,
            latency={"ttfa_ms": 900, "answer_webhook_ms": 330},
            usage={"llm_input_tokens": 10},
            event_seq=7,
        )
    row = await call_row(rw_engine, tenant_id, call_id)
    assert (row.latency, row.usage, row.ended_at) == (
        {"answer_webhook_ms": 330, "ttfa_ms": 900},
        {"llm_input_tokens": 10},
        ended_at,
    )
    assert await events(rw_engine, tenant_id, call_id) == [
        (7, "call_ended", {"ended_reason": "callee_hangup", "source": "engine"})
    ]


async def test_finalise_numbers_its_event_after_the_last_one(rw_engine):
    tenant_id, call_id = await live_call(rw_engine, "routing")
    async with tenant_tx(rw_engine, tenant_id) as conn:
        for seq in (1, 2):
            await conn.execute(
                insert(CallEvent).values(id=new_id(), tenant_id=tenant_id, call_id=call_id, seq=seq, type="probe")
            )
        assert await finalise_call(conn, call_id=call_id, ended_reason="lost", source="reconciler")
    assert [event[:2] for event in await events(rw_engine, tenant_id, call_id)] == [
        (1, "probe"),
        (2, "probe"),
        (3, "call_ended"),
    ]
    row = await call_row(rw_engine, tenant_id, call_id)
    assert (row.latency, row.usage) == ({}, {})


@pytest.mark.parametrize(("code", "detail"), [("4590", "anchoring"), ("2070", "anchoring"), ("5030", "concurrency")])
async def test_finalise_reclassifies_a_callee_hangup_with_a_carrier_cause(rw_engine, code, detail):
    tenant_id, call_id = await live_call(rw_engine, carrier_cause_code=code)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert await finalise_call(conn, call_id=call_id, ended_reason="callee_hangup", source="engine", event_seq=3)
    row = await call_row(rw_engine, tenant_id, call_id)
    assert (row.status, row.ended_reason, row.carrier_cause_code) == ("ended", "carrier_error", code)
    assert await events(rw_engine, tenant_id, call_id) == [
        (3, "call_ended", {"ended_reason": "carrier_error", "source": "engine"}),
        (4, "carrier_error", {"code": code, "detail": detail}),
    ]


@pytest.mark.parametrize(
    ("code", "ended_reason"), [("4000", "callee_hangup"), (None, "callee_hangup"), ("4590", "goals_met")]
)
async def test_finalise_keeps_the_reason_unless_a_callee_hangup_has_a_mapped_cause(rw_engine, code, ended_reason):
    tenant_id, call_id = await live_call(rw_engine, carrier_cause_code=code)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert await finalise_call(conn, call_id=call_id, ended_reason=ended_reason, source="engine")
    row = await call_row(rw_engine, tenant_id, call_id)
    assert (row.status, row.ended_reason, row.carrier_cause_code) == ("ended", ended_reason, code)
    assert await events(rw_engine, tenant_id, call_id) == [
        (1, "call_ended", {"ended_reason": ended_reason, "source": "engine"})
    ]


async def test_finish_call_releases_the_slot_and_defers_one_postcall(pg, rw_engine, jobs):
    tenant_id, call_id = await live_call(rw_engine)
    await heartbeat(rw_engine, "local")
    assert await reserve(rw_engine, call_id, tenant_id, "inbound") == "local"

    async def finish(ended_reason: str, slot_reason: str) -> bool:
        return await finish_call(
            rw_engine,
            jobs,
            tenant_id=tenant_id,
            call_id=call_id,
            ended_reason=ended_reason,
            slot_reason=slot_reason,
            source="engine",
            latency={"ttfa_ms": 700},
        )

    assert await finish("callee_hangup", "completed") is True
    assert await finish("lost", "leak") is False
    with psycopg.connect(pg.superuser_dsn) as conn:
        slots = conn.execute(
            "select release_reason, released_at is not null from app.engine_slots where call_id = %s", (call_id,)
        ).fetchall()
    assert slots == [("completed", True)]
    assert postcall_jobs(pg) == [
        ("postcall", "postcall", f"postcall:{call_id}", {"call_id": str(call_id), "tenant_id": str(tenant_id)}, "todo")
    ]
    row = await call_row(rw_engine, tenant_id, call_id)
    assert (row.status, row.ended_reason, row.post_call_status, row.latency) == (
        "ended",
        "callee_hangup",
        "pending",
        {"ttfa_ms": 700},
    )


async def test_finalise_keeps_declined(rw_engine, jobs):
    tenant_id, call_id = await live_call(rw_engine, recording_status="declined", fields={"source": "api"})
    await heartbeat(rw_engine, "local")
    assert await reserve(rw_engine, call_id, tenant_id, "inbound") == "local"
    assert await finish_call(
        rw_engine,
        jobs,
        tenant_id=tenant_id,
        call_id=call_id,
        ended_reason="goals_met",
        slot_reason="completed",
        source="engine",
        fields={"reason": "billing", "message": {"text": "kal call kijiye"}},
    )
    row = await call_row(rw_engine, tenant_id, call_id)
    assert (row.recording_status, row.fields) == (
        "declined",
        {"source": "api", "reason": "billing", "message": {"text": "kal call kijiye"}},
    )


async def test_finalize_counts_connected_calls_only(rw_engine):
    tenant = await insert_tenant(rw_engine, slug="acme")
    tenant_id, contact_id, placeholder_id = tenant.tenant_id, new_id(), new_id()
    async with tenant_tx(rw_engine, tenant_id) as conn:
        await conn.execute(
            insert(Contact).values(
                [
                    {"id": contact_id, "tenant_id": tenant_id, "phone_e164": "+919000000002", "source": "csv"},
                    {"id": placeholder_id, "tenant_id": tenant_id, "phone_e164": "+919000000005", "source": "unknown"},
                ]
            )
        )
    started = datetime(2026, 10, 25, 9, 0, tzinfo=UTC)
    connected = {"direction": "inbound", "status": "in_progress", "media_started_at": started}
    calls = {
        "connected": await insert_call(rw_engine, tenant_id, contact_id=contact_id, **connected),
        "placeholder": await insert_call(rw_engine, tenant_id, contact_id=placeholder_id, **connected),
        "never_connected": await insert_call(
            rw_engine, tenant_id, contact_id=contact_id, direction="inbound", status="answering"
        ),
        "test": await insert_call(rw_engine, tenant_id, contact_id=contact_id, is_test=True, **connected),
        "unknown": await insert_call(rw_engine, tenant_id, **connected),
    }
    ended = {name: datetime(2026, 10, 25, 9, minute, tzinfo=UTC) for minute, name in enumerate(calls, 1)}
    for name, call_id in calls.items():
        async with tenant_tx(rw_engine, tenant_id) as conn:
            assert await finalise_call(
                conn, call_id=call_id, ended_reason="goals_met", source="engine", ended_at=ended[name]
            )
    async with tenant_tx(rw_engine, tenant_id) as conn:
        rows = {row.id: row for row in await conn.execute(select(Contact))}
    assert (rows[contact_id].calls_count, rows[contact_id].last_called_at) == (1, ended["connected"])
    assert (rows[placeholder_id].calls_count, rows[placeholder_id].last_called_at) == (1, ended["placeholder"])
    assert rows[contact_id].last_outcome is None


async def test_finalize_counts_nothing_when_it_loses(rw_engine):
    tenant = await insert_tenant(rw_engine, slug="acme")
    tenant_id, contact_id = tenant.tenant_id, new_id()
    async with tenant_tx(rw_engine, tenant_id) as conn:
        await conn.execute(
            insert(Contact).values(id=contact_id, tenant_id=tenant_id, phone_e164="+919000000002", source="csv")
        )
    call_id = await insert_call(
        rw_engine,
        tenant_id,
        contact_id=contact_id,
        direction="inbound",
        status="in_progress",
        media_started_at=datetime.now(UTC),
    )
    for _ in range(2):
        async with tenant_tx(rw_engine, tenant_id) as conn:
            await finalise_call(conn, call_id=call_id, ended_reason="goals_met", source="engine")
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert await conn.scalar(select(Contact.calls_count)) == 1
