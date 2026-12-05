import psycopg
from factories import heartbeat, insert_phone_number, insert_tenant

from kahiye.core.ids import new_id
from kahiye.postcall import reserve_slot


def open_slots(pg) -> list[tuple]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(
            "select direction, count(*) from app.engine_slots where released_at is null group by 1 order by 1"
        ).fetchall()


async def test_reserve_slot_outbound_never_takes_the_inbound_reserve(pg, rw_engine):
    tenant = await insert_tenant(rw_engine, slug="acme")
    await insert_phone_number(rw_engine, tenant.tenant_id, e164="+919000000001", inbound_reserve_slots=2)
    await heartbeat(rw_engine, "h1a", cap=6)
    async with rw_engine.begin() as conn:
        outbound = [await reserve_slot(conn, new_id(), tenant.tenant_id, "outbound") for _ in range(5)]
        inbound = await reserve_slot(conn, new_id(), tenant.tenant_id, "inbound")
    assert outbound == ["h1a", "h1a", "h1a", "h1a", None]
    assert inbound == "h1a"
    assert open_slots(pg) == [("inbound", 1), ("outbound", 4)]


async def test_reserve_slot_is_idempotent_for_an_open_slot(pg, rw_engine):
    tenant = await insert_tenant(rw_engine, slug="acme")
    await heartbeat(rw_engine, "h1a", cap=6)
    call_id = new_id()
    async with rw_engine.begin() as conn:
        assert await reserve_slot(conn, call_id, tenant.tenant_id, "outbound") == "h1a"
        assert await reserve_slot(conn, call_id, tenant.tenant_id, "outbound") == "h1a"
    assert open_slots(pg) == [("outbound", 1)]
