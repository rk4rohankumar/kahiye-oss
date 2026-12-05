from factories import heartbeat, insert_tenant, reserve
from sqlalchemy import text

from kahiye.core.ids import new_id


async def open_slots(engine, replica_id: str | None = None) -> list[tuple]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text("select * from platform.open_engine_slots(:replica_id)"), {"replica_id": replica_id}
        )
        return [tuple(row) for row in rows]


async def test_open_engine_slots_lists_every_tenant_with_no_tenant_set(rw_engine):
    acme, globex = await insert_tenant(rw_engine, slug="acme"), await insert_tenant(rw_engine, slug="globex")
    for replica in ("h1a", "h1b"):
        await heartbeat(rw_engine, replica, cap=2)
    first, second = new_id(), new_id()
    assert await reserve(rw_engine, first, acme.tenant_id, "inbound") == "h1a"
    assert await reserve(rw_engine, second, globex.tenant_id, "outbound") == "h1b"
    rows = await open_slots(rw_engine)
    assert [row[:4] for row in rows] == [
        (first, acme.tenant_id, "h1a", "inbound"),
        (second, globex.tenant_id, "h1b", "outbound"),
    ]
    assert rows[0][4] <= rows[1][4]
    async with rw_engine.connect() as conn:
        assert (await conn.execute(text("select count(*) from platform.open_engine_slots()"))).scalar_one() == 2


async def test_open_engine_slots_filters_by_replica(rw_engine):
    acme = await insert_tenant(rw_engine, slug="acme")
    for replica in ("h1a", "h1b"):
        await heartbeat(rw_engine, replica, cap=2)
    calls = [new_id() for _ in range(3)]
    assert [await reserve(rw_engine, call, acme.tenant_id, "inbound") for call in calls] == ["h1a", "h1b", "h1a"]
    assert [row[0] for row in await open_slots(rw_engine, "h1a")] == [calls[0], calls[2]]
    assert [row[0] for row in await open_slots(rw_engine, "h1b")] == [calls[1]]
    assert await open_slots(rw_engine, "local") == []


async def test_open_engine_slots_omits_released_slots(rw_engine):
    acme = await insert_tenant(rw_engine, slug="acme")
    await heartbeat(rw_engine, "h1a", cap=2)
    kept, released = new_id(), new_id()
    for call in (kept, released):
        await reserve(rw_engine, call, acme.tenant_id, "inbound")
    async with rw_engine.begin() as conn:
        await conn.execute(text("select platform.release_engine_slot(:call_id, 'completed')"), {"call_id": released})
    assert [row[0] for row in await open_slots(rw_engine)] == [kept]
