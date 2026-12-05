import asyncio
import time

import pytest
from factories import insert_tenant
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from kahiye.core.db import DB_UNREACHABLE, create_engine, fail_fast_tenant_tx
from kahiye.core.models.tenancy import Tenant


async def test_fail_fast_tx_refuses_a_closed_port_quickly():
    engine = create_engine("postgresql://app_rw:unused@127.0.0.1:9/kahiye")
    started = time.monotonic()
    with pytest.raises(DB_UNREACHABLE):
        async with fail_fast_tenant_tx(engine, None):
            pass
    assert time.monotonic() - started < 0.5
    await engine.dispose()


async def test_fail_fast_tx_gives_up_on_a_silent_server_within_half_a_second():
    async def accept_and_stay_silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(10)

    server = await asyncio.start_server(accept_and_stay_silent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    engine = create_engine(f"postgresql://app_rw:unused@127.0.0.1:{port}/kahiye")
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        async with fail_fast_tenant_tx(engine, None):
            pass
    elapsed = time.monotonic() - started
    assert 0.3 <= elapsed < 0.5
    await engine.dispose()
    server.close()


async def test_fail_fast_tx_times_out_a_slow_statement(rw_engine):
    started = time.monotonic()
    with pytest.raises(DBAPIError, match="canceling statement due to statement timeout"):
        async with fail_fast_tenant_tx(rw_engine, None) as conn:
            await conn.execute(text("select pg_sleep(1)"))
    assert time.monotonic() - started < 0.9


async def test_fail_fast_tx_scopes_rls_to_the_tenant(rw_engine):
    acme = await insert_tenant(rw_engine, slug="acme")
    await insert_tenant(rw_engine, slug="globex")
    async with fail_fast_tenant_tx(rw_engine, acme.tenant_id) as conn:
        assert (await conn.execute(select(Tenant.slug))).scalars().all() == ["acme"]
    async with fail_fast_tenant_tx(rw_engine, None) as conn:
        assert (await conn.execute(select(Tenant.slug))).scalars().all() == []


async def test_statement_timeout_does_not_leak_to_the_next_checkout(pg):
    engine = create_engine(pg.app_rw_dsn, pool_size=1, max_overflow=0)
    acme = await insert_tenant(engine, slug="acme")
    async with fail_fast_tenant_tx(engine, acme.tenant_id, statement_timeout="250ms") as conn:
        assert await conn.scalar(text("show statement_timeout")) == "250ms"
    async with engine.connect() as conn:
        assert await conn.scalar(text("show statement_timeout")) == "5s"
        assert await conn.scalar(text("select current_setting('app.tenant_id', true)")) in (None, "")
        await conn.execute(text("select pg_sleep(0.6)"))
    await engine.dispose()
