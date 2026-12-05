from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
import procrastinate
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.audio.speech import Speech, speech_for
from kahiye.callee.breaker import Breakers
from kahiye.callee.lookup import LookupClient
from kahiye.core.anchoring import IpRanges, Resolver, resolve_host
from kahiye.core.db import create_engine, required_dsn
from kahiye.core.email import EmailBackend, email_backend
from kahiye.core.kms import Kms, kms_from_settings
from kahiye.core.safe_http import SafeHttp
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage
from kahiye.jobs import app as jobs_app

HTTP_TIMEOUT_S = 15.0


@dataclass
class ApiDeps:
    settings: Settings
    db: AsyncEngine
    jobs: procrastinate.App
    auth_db: AsyncEngine
    email: EmailBackend
    storage: Storage
    speech: Speech
    http: httpx.AsyncClient
    kms: Kms
    ip_ranges: IpRanges
    safe_http: SafeHttp
    lookup: LookupClient
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    resolve: Resolver = resolve_host


def api_deps(request: Request) -> ApiDeps:
    return request.app.state.deps


@asynccontextmanager
async def open_api_deps(settings: Settings) -> AsyncIterator[ApiDeps]:
    dsn = required_dsn(settings, "database_url")
    db = create_engine(dsn, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow)
    auth_db = create_engine(required_dsn(settings, "auth_database_url"), pool_size=2, max_overflow=0)
    jobs = jobs_app.with_connector(procrastinate.PsycopgConnector(conninfo=dsn, min_size=1, max_size=2))
    try:
        async with jobs.open_async(), httpx.AsyncClient(timeout=HTTP_TIMEOUT_S) as http:
            kms, safe_http = kms_from_settings(settings), SafeHttp(http, vpc_cidr=settings.vpc_cidr)
            # Preview lookups are dry runs (Ruling 6): no auth-failure alert hook. Breakers are per process.
            lookup = LookupClient(safe_http, kms, Breakers())
            try:
                yield ApiDeps(
                    settings,
                    db,
                    jobs,
                    auth_db,
                    email_backend(settings),
                    Storage(settings),
                    speech_for(settings, http),
                    http,
                    kms,
                    IpRanges(http),
                    safe_http,
                    lookup,
                )
            finally:
                await lookup.drain()
    finally:
        await auth_db.dispose()
        await db.dispose()
