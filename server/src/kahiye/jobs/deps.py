from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

import httpx
import procrastinate
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.audio import Speech, speech_for
from kahiye.callee.breaker import Breakers
from kahiye.callee.lookup import LookupClient
from kahiye.core.db import create_engine, required_dsn
from kahiye.core.email import EmailBackend, email_backend
from kahiye.core.kms import Kms, kms_from_settings
from kahiye.core.safe_http import SafeHttp
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage
from kahiye.telephony.creds import SecretCache

HTTP_TIMEOUT_S = 10.0


@dataclass
class JobDeps:
    settings: Settings
    db: AsyncEngine
    storage: Storage
    kms: Kms
    secrets: SecretCache
    http: httpx.AsyncClient
    speech: Speech
    jobs: procrastinate.App
    safe_http: SafeHttp
    email: EmailBackend
    lookup: LookupClient
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)


@asynccontextmanager
async def open_job_deps(settings: Settings, jobs: procrastinate.App) -> AsyncIterator[JobDeps]:
    kms = kms_from_settings(settings)
    db = create_engine(
        required_dsn(settings, "database_url"), pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow
    )
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_S) as http:
            safe_http = SafeHttp(http, vpc_cidr=settings.vpc_cidr)
            speech = speech_for(settings, http)
            storage, secrets, email = Storage(settings), SecretCache(kms), email_backend(settings)

            async def alert(tenant_id: UUID, integration_id: UUID) -> None:
                from kahiye.jobs.alerts import defer_lookup_auth_alert  # alerts imports this module

                await defer_lookup_auth_alert(jobs, tenant_id, integration_id)

            lookup = LookupClient(safe_http, kms, Breakers(), on_auth_failure=alert)
            try:
                yield JobDeps(settings, db, storage, kms, secrets, http, speech, jobs, safe_http, email, lookup)
            finally:
                await lookup.drain()
    finally:
        await db.dispose()
