import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import sqlalchemy.exc
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from kahiye.core.settings import Settings

LIBPQ = "postgresql://"
DB_UNREACHABLE: tuple[type[BaseException], ...] = (
    TimeoutError,
    OSError,
    sqlalchemy.exc.DBAPIError,
    sqlalchemy.exc.TimeoutError,
)


def sqlalchemy_url(dsn: str) -> str:
    if not dsn.startswith(LIBPQ):
        raise ValueError("expected a postgresql:// URL")
    return "postgresql+psycopg://" + dsn.removeprefix(LIBPQ)


def required_dsn(settings: Settings, field: str) -> str:
    settings.require(field)
    return getattr(settings, field).get_secret_value()


def create_engine(dsn: str, *, pool_size: int = 5, max_overflow: int = 2) -> AsyncEngine:
    return create_async_engine(sqlalchemy_url(dsn), pool_size=pool_size, max_overflow=max_overflow, pool_pre_ping=True)


@asynccontextmanager
async def tenant_tx(engine: AsyncEngine, tenant_id: UUID) -> AsyncIterator[AsyncConnection]:
    async with engine.begin() as conn:
        await conn.execute(text("select set_config('app.tenant_id', :tenant_id, true)"), {"tenant_id": str(tenant_id)})
        yield conn


@asynccontextmanager
async def fail_fast_tenant_tx(
    engine: AsyncEngine, tenant_id: UUID | None, *, acquire_s: float = 0.3, statement_timeout: str = "500ms"
) -> AsyncIterator[AsyncConnection]:
    async with asyncio.timeout(acquire_s):
        conn = await engine.connect()
    try:
        async with conn.begin():
            await conn.execute(
                text(
                    "select set_config('statement_timeout', :timeout, true), set_config('app.tenant_id', :tenant, true)"
                ),
                {"timeout": statement_timeout, "tenant": str(tenant_id or "")},
            )
            yield conn
    finally:
        await conn.close()
