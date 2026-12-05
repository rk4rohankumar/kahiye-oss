import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

import httpx
import procrastinate
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.audio import Speech, speech_for
from kahiye.audio.cache import AudioCache
from kahiye.callee.breaker import Breakers
from kahiye.callee.lookup import LookupClient
from kahiye.core.db import create_engine, required_dsn
from kahiye.core.kms import Kms, kms_from_settings
from kahiye.core.safe_http import SafeHttp
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage
from kahiye.engine.fakes import FakeProviders
from kahiye.engine.media import WebRTCPeers
from kahiye.engine.pipeline import LiveProviders, providers_for
from kahiye.jobs import app as jobs_app
from kahiye.jobs.alerts import defer_lookup_auth_alert
from kahiye.telephony.creds import SecretCache
from kahiye.telephony.plivo.adapter import PlivoAdapter

HTTP_TIMEOUT_S = 10.0


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class ReplicaState:
    state: Literal["starting", "ready", "draining", "stopped"] = "starting"
    last_ok: float | None = None


@dataclass
class EngineDeps:
    settings: Settings
    db: AsyncEngine
    http: httpx.AsyncClient
    adapter: PlivoAdapter
    storage: Storage
    kms: Kms
    secrets: SecretCache
    speech: Speech
    jobs: procrastinate.App
    audio: AudioCache
    providers: LiveProviders | FakeProviders
    lookup: LookupClient
    clock: Callable[[], datetime] = utc_now
    replica: ReplicaState = field(default_factory=ReplicaState)
    background: set[asyncio.Task[None]] = field(default_factory=set)
    peers: WebRTCPeers = field(default_factory=WebRTCPeers)


@asynccontextmanager
async def open_deps(settings: Settings) -> AsyncIterator[EngineDeps]:
    kms, dsn = kms_from_settings(settings), required_dsn(settings, "database_url")
    db = create_engine(dsn, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow)
    jobs = jobs_app.with_connector(procrastinate.PsycopgConnector(conninfo=dsn, min_size=1, max_size=2))
    try:
        async with jobs.open_async(), httpx.AsyncClient(timeout=HTTP_TIMEOUT_S) as http:
            storage = Storage(settings)

            async def alert(tenant_id: UUID, integration_id: UUID) -> None:
                await defer_lookup_auth_alert(jobs, tenant_id, integration_id)

            lookup = LookupClient(SafeHttp(http, vpc_cidr=settings.vpc_cidr), kms, Breakers(), on_auth_failure=alert)
            deps = EngineDeps(
                settings,
                db,
                http,
                PlivoAdapter(http),
                storage,
                kms,
                SecretCache(kms),
                speech_for(settings, http),
                jobs,
                AudioCache(storage),
                providers_for(settings),
                lookup,
            )
            try:
                yield deps
            finally:
                await deps.peers.close_all()
                await lookup.drain()
            await asyncio.gather(*deps.background, return_exceptions=True)
    finally:
        await db.dispose()
