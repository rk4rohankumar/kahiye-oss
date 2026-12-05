import asyncio

import psycopg
import pytest
from factories import heartbeat, insert_phone_number, insert_tenant, reserve
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from kahiye.core.db import create_engine
from kahiye.core.ids import new_id


def open_slots(pg) -> list[tuple]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(
            "select replica_id, count(*) from app.engine_slots where released_at is null group by 1 order by 1"
        ).fetchall()


async def test_reserve_admits_inbound_up_to_capacity_and_outbound_only_outside_the_reserve(pg, rw_engine):
    tenant = await insert_tenant(rw_engine, slug="acme")
    await insert_phone_number(rw_engine, tenant.tenant_id, e164="+919000000001", inbound_reserve_slots=2)
    for replica in ("h1a", "h1b"):
        await heartbeat(rw_engine, replica, cap=2)
    outbound = [await reserve(rw_engine, new_id(), tenant.tenant_id, "outbound") for _ in range(3)]
    web = await reserve(rw_engine, new_id(), tenant.tenant_id, "web")
    inbound = [await reserve(rw_engine, new_id(), tenant.tenant_id, "inbound") for _ in range(3)]
    assert outbound == ["h1a", "h1b", None]
    assert web is None
    assert inbound == ["h1a", "h1b", None]
    assert open_slots(pg) == [("h1a", 2), ("h1b", 2)]


async def test_reserve_is_idempotent_for_an_open_slot(pg, rw_engine):
    await heartbeat(rw_engine, "h1a", cap=2)
    call_id, tenant_id = new_id(), new_id()
    assert await reserve(rw_engine, call_id, tenant_id, "inbound") == "h1a"
    assert await reserve(rw_engine, call_id, tenant_id, "inbound") == "h1a"
    assert open_slots(pg) == [("h1a", 1)]


async def test_released_call_can_reserve_again(pg, rw_engine):
    await heartbeat(rw_engine, "h1a", cap=2)
    call_id, tenant_id = new_id(), new_id()
    assert await reserve(rw_engine, call_id, tenant_id, "outbound") == "h1a"
    async with rw_engine.begin() as conn:
        await conn.execute(text("select platform.release_engine_slot(:call_id, 'not_connected')"), {"call_id": call_id})
    assert await reserve(rw_engine, call_id, tenant_id, "outbound") == "h1a"
    with psycopg.connect(pg.superuser_dsn) as conn:
        rows = conn.execute(
            "select release_reason from app.engine_slots where call_id = %s order by reserved_at", (call_id,)
        ).fetchall()
    assert rows == [("not_connected",), (None,)]


async def test_stale_or_not_ready_replicas_are_excluded(pg, rw_engine):
    await heartbeat(rw_engine, "h1a", cap=2)
    await heartbeat(rw_engine, "h1b", state="draining", cap=2)
    with psycopg.connect(pg.superuser_dsn) as conn:
        conn.execute(
            "update app.engine_replicas set heartbeat_at = now() - interval '20 seconds' where replica_id = 'h1a'"
        )
    assert await reserve(rw_engine, new_id(), new_id(), "inbound") is None
    await heartbeat(rw_engine, "h1c", cap=2)
    assert await reserve(rw_engine, new_id(), new_id(), "inbound") == "h1c"


async def test_reserve_picks_lowest_utilisation_then_used_then_replica_id(rw_engine):
    await heartbeat(rw_engine, "h1b", cap=4)
    await heartbeat(rw_engine, "h1a", cap=2)
    chosen = [await reserve(rw_engine, new_id(), new_id(), "inbound") for _ in range(7)]
    assert chosen == ["h1a", "h1b", "h1b", "h1a", "h1b", "h1b", None]


async def test_reserve_caps_reserve_at_capacity_minus_one(rw_engine):
    tenant = await insert_tenant(rw_engine, slug="acme")
    await insert_phone_number(rw_engine, tenant.tenant_id, e164="+919000000001", inbound_reserve_slots=10)
    for replica in ("h1a", "h1b"):
        await heartbeat(rw_engine, replica, cap=2)
    outbound = [await reserve(rw_engine, new_id(), tenant.tenant_id, "outbound") for _ in range(2)]
    assert outbound == ["h1a", None]
    assert await reserve(rw_engine, new_id(), tenant.tenant_id, "inbound") == "h1b"


@pytest.mark.parametrize("direction", ["inbound", "outbound", "web"])
async def test_reserve_returns_null_without_eligible_replicas(rw_engine, direction):
    assert await reserve(rw_engine, new_id(), new_id(), direction) is None


async def test_concurrent_reservations_never_exceed_caps(pg, rw_engine):
    tenant = await insert_tenant(rw_engine, slug="acme")
    await insert_phone_number(rw_engine, tenant.tenant_id, e164="+919000000001", inbound_reserve_slots=2)
    for replica in ("h1a", "h1b"):
        await heartbeat(rw_engine, replica, cap=2)
    engine = create_engine(pg.app_rw_dsn, pool_size=20, max_overflow=0)
    try:
        granted = await asyncio.gather(*(reserve(engine, new_id(), tenant.tenant_id, "outbound") for _ in range(20)))
    finally:
        await engine.dispose()
    assert sorted(r for r in granted if r is not None) == ["h1a", "h1b"]
    assert open_slots(pg) == [("h1a", 1), ("h1b", 1)]


@pytest.mark.parametrize(
    "statement",
    [
        "select id from app.engine_slots",
        "insert into app.engine_slots (replica_id, call_id, tenant_id, direction)"
        " values ('h1a', gen_random_uuid(), gen_random_uuid(), 'inbound')",
        "update app.engine_slots set released_at = now()",
        "delete from app.engine_slots",
    ],
)
async def test_app_rw_cannot_touch_engine_slots_directly(rw_engine, statement):
    with pytest.raises(DBAPIError, match="permission denied for table engine_slots") as caught:
        async with rw_engine.begin() as conn:
            await conn.execute(text(statement))
    assert isinstance(caught.value.orig, psycopg.errors.InsufficientPrivilege)
