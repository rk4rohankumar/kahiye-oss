import asyncio
import base64
import json
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import lookup_server
import procrastinate
import respx
from browser_peer import FakeBrowser
from factories import PLIVO_AUTH_ID, insert_call, insert_carrier_account, insert_phone_number, minio_fields
from plivo_forms import PLIVO_TOKEN, answer_form, outbound_answer_form, sign_post
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.audio import speech_for
from kahiye.callee.breaker import Breakers
from kahiye.callee.lookup import LookupClient
from kahiye.contracts import CallTokenClaims, CompiledCall, HoursWindow, TurnProfile, config_hash
from kahiye.contracts.compiled import CompiledTurnProfile
from kahiye.contracts.turn_profile import SmartTurnStop, SpeechTimeoutStop
from kahiye.core.db import tenant_tx
from kahiye.core.email import email_backend
from kahiye.core.ids import new_id
from kahiye.core.kms import Kms, kms_from_settings, secret_context
from kahiye.core.models.runtime import Call, CallSnapshot
from kahiye.core.models.telephony import A2pDeclaration, CallingPolicy, CarrierAccount, PhoneNumber
from kahiye.core.models.tenancy import Secret, Tenant
from kahiye.core.safe_http import SafeHttp
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage
from kahiye.core.tokens import verify_token
from kahiye.engine.app import create_app
from kahiye.engine.deps import EngineDeps, open_deps
from kahiye.engine.fakes import FakeProviders, FakeScript
from kahiye.engine.media import FakeMedia, WebRTCMedia, WebRTCMeter
from kahiye.engine.socket import ClaimedCall, claim_media
from kahiye.jobs import app as jobs_app
from kahiye.jobs.deps import JobDeps
from kahiye.outbound.dial import dial_call
from kahiye.telephony.base import StreamStart
from kahiye.telephony.creds import SecretCache
from kahiye.tenants.service import create_tenant
from kahiye.tenants.settings import TenantLimits, TenantSettings

VOICE_BASE = "https://voice.example.test"
KEY = base64.b64encode(bytes(range(32))).decode()
STREAM_URL = re.compile(r">(wss://[^<]+)</Stream>")
CALL_UUID = "00000000-0000-4000-8000-000000000001"
STREAM_ID = "11111111-1111-4111-8111-111111111101"
CALLEE = "+919000000002"
REQUEST_UUID = "22222222-2222-4222-8222-222222222201"
MAKE_CALL = f"https://api.plivo.com/v1/Account/{PLIVO_AUTH_ID}/Call/"
FIXED_NOW = datetime(2026, 10, 5, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
ALL_DAY = HoursWindow(days=["mon", "tue", "wed", "thu", "fri", "sat", "sun"], start="00:00", end="23:59")
SEEDED_PROFILES = ("pstn_a", "pstn_b", "pstn_c", "pstn_v1")
LOOKUP_IP = "203.0.113.10"


def stop_timeout_s(profile: TurnProfile) -> float:
    [entry] = profile.user_turn_strategies.stop
    if isinstance(entry, SpeechTimeoutStop):
        return entry.seconds
    if isinstance(entry, SmartTurnStop):
        return entry.fallback_timeout_s
    return entry.timeout_s


def with_profile(call: ClaimedCall, config: TurnProfile) -> ClaimedCall:
    turn_profile = CompiledTurnProfile(
        name=config.name, version=config.version, config=config, hash=config_hash(config)
    )
    return replace(call, compiled=call.compiled.model_copy(update={"turn_profile": turn_profile}))


@dataclass(frozen=True)
class SeededTenant:
    tenant_id: UUID
    phone_number_id: UUID
    carrier_account_id: UUID
    agent_version_id: UUID
    persona_version_id: UUID


async def seed_inbound_tenant(
    db: AsyncEngine,
    kms: Kms,
    *,
    slug: str = "demo",
    number: str = "+919000000001",
    fallback: str | None = "+919000000003",
    status: str = "active",
    max_concurrent_calls: int | None = None,
) -> SeededTenant:
    ids = await create_tenant(
        db,
        slug=slug,
        legal_name="Demo",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(
            fallback_e164=fallback, limits=TenantLimits(max_concurrent_calls=max_concurrent_calls)
        ),
    )
    account_id = await insert_carrier_account(db, ids.tenant_id)
    phone_number_id = await insert_phone_number(db, ids.tenant_id, e164=number)
    async with tenant_tx(db, ids.tenant_id) as conn:
        secret_id = await conn.scalar(select(CarrierAccount.token_secret_id).where(CarrierAccount.id == account_id))
        assert secret_id is not None
        ciphertext, key_id = kms.encrypt(PLIVO_TOKEN.encode(), secret_context(ids.tenant_id, secret_id))
        await conn.execute(
            update(Secret).where(Secret.id == secret_id).values(ciphertext=ciphertext, kms_key_id=key_id)
        )
        await conn.execute(update(Tenant).values(status=status))
    return SeededTenant(ids.tenant_id, phone_number_id, account_id, ids.agent_version_id, ids.persona_version_id)


async def seed_outbound_tenant(
    db: AsyncEngine,
    kms: Kms,
    *,
    slug: str = "demo",
    number: str = "+919000000001",
    status: str = "active",
    a2p_status: str | None = "recorded",
    windows: Sequence[HoursWindow] | None = (ALL_DAY,),
    purpose: str = "service",
) -> SeededTenant:
    tenant = await seed_inbound_tenant(db, kms, slug=slug, number=number, status=status)
    async with tenant_tx(db, tenant.tenant_id) as conn:
        if a2p_status is not None:
            declaration_id = new_id()
            await conn.execute(
                insert(A2pDeclaration).values(
                    id=declaration_id,
                    tenant_id=tenant.tenant_id,
                    cli_ranges=[number],
                    purposes=["service"],
                    status=a2p_status,
                )
            )
            await conn.execute(
                update(PhoneNumber)
                .where(PhoneNumber.id == tenant.phone_number_id)
                .values(a2p_declaration_id=declaration_id)
            )
        if windows is not None:
            await conn.execute(
                insert(CallingPolicy).values(
                    id=new_id(),
                    tenant_id=tenant.tenant_id,
                    purpose=purpose,
                    windows=[window.model_dump(mode="json") for window in windows],
                )
            )
    return tenant


async def queued_intent(
    db: AsyncEngine, tenant: SeededTenant, *, number: str = "+919000000001", to: str = CALLEE, **columns: Any
) -> UUID:
    values = {"phone_number_id": tenant.phone_number_id, "from_e164": number, "to_e164": to, "not_before": FIXED_NOW}
    return await insert_call(db, tenant.tenant_id, **values | columns)


def job_deps(
    settings: Settings,
    db: AsyncEngine,
    *,
    clock: Callable[[], datetime],
    http: httpx.AsyncClient,
    jobs: procrastinate.App = jobs_app,
    lookup: LookupClient | None = None,
) -> JobDeps:
    kms = kms_from_settings(settings)
    speech, safe_http = speech_for(settings, http), SafeHttp(http)
    storage, secrets = Storage(settings), SecretCache(kms)
    return JobDeps(
        settings,
        db,
        storage,
        kms,
        secrets,
        http,
        speech,
        jobs,
        safe_http,
        email=email_backend(settings),
        lookup=lookup or LookupClient(safe_http, kms, Breakers()),
        clock=clock,
    )


async def outbound_dialing(
    deps: EngineDeps,
    tenant: SeededTenant,
    *,
    before_dial: Callable[[UUID], Awaitable[None]] | None = None,
    **columns: Any,
) -> tuple[UUID, str]:
    call_id = await queued_intent(deps.db, tenant, **columns)
    if before_dial is not None:
        await before_dial(call_id)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(MAKE_CALL).respond(201, json={"request_uuid": REQUEST_UUID})
        placed = job_deps(deps.settings, deps.db, clock=deps.clock, http=deps.http)
        assert await dial_call(placed, deps.adapter, call_id=call_id, tenant_id=tenant.tenant_id) == "placed"
    return call_id, urlsplit(json.loads(route.calls.last.request.content)["answer_url"]).path


def engine_settings(pg: Any, minio: dict[str, str] | None = None, **overrides: Any) -> Settings:
    fields = {
        "env": "test",
        "provider_mode": "fake",
        "replica_id": "local",
        "voice_base_url": VOICE_BASE,
        "database_url": pg.app_rw_dsn,
        "dev_kms_key": KEY,
        "kahiye_token_key_1": KEY,
        "phone_hmac_key": KEY,
    }
    return Settings.model_validate(fields | (minio_fields(minio) if minio else {}) | overrides)


async def stub_resolver(host: str, port: int) -> list[str]:
    """Every tenant lookup host resolves to the pinned documentation address that respx routes match."""
    return [LOOKUP_IP]


@asynccontextmanager
async def engine_deps(settings: Settings, *, stub_lookup: bool = False, **overrides: Any) -> AsyncIterator[EngineDeps]:
    """`stub_lookup` swaps the lookup client for one on the same http client with `stub_resolver`, so a respx
    route on `https://{LOOKUP_IP}:443/...` (e.g. `mount_example_lookup`) answers the tenant lookup."""
    async with open_deps(settings) as deps:
        if stub_lookup:
            overrides.setdefault(
                "lookup", LookupClient(SafeHttp(deps.http, resolver=stub_resolver), deps.kms, Breakers())
            )
        yield replace(deps, **overrides)


def mount_example_lookup(router: respx.MockRouter, url: str) -> respx.Route:
    """Serves `url` from examples/lookup-server in process (ASGI, no socket); it verifies the signature against
    LOOKUP_SIGNING_SECRET, so the caller sets that to the integration's signing secret."""
    transport = httpx.ASGITransport(lookup_server.app)

    async def forward(request: httpx.Request) -> httpx.Response:
        local = httpx.Request(
            "POST", "http://lookup.example.test/lookup", headers=request.headers, content=request.content
        )
        response = await transport.handle_async_request(local)
        return httpx.Response(response.status_code, headers=response.headers, content=await response.aread())

    return router.post(url).mock(side_effect=forward)


@asynccontextmanager
async def engine_client(deps: EngineDeps) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(create_app(deps.settings, deps=deps))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8101") as client:
        yield client


async def post_signed(
    client: httpx.AsyncClient, path: str, form: dict[str, str], *, token: str = PLIVO_TOKEN
) -> httpx.Response:
    return await client.post(path, data=form, headers=sign_post(VOICE_BASE + path, form, token=token))


async def answered_call(deps: EngineDeps, *, call_uuid: str) -> tuple[str, CallTokenClaims]:
    async with engine_client(deps) as client:
        response = await post_signed(client, "/plivo/answer", answer_form(call_uuid))
    match = STREAM_URL.search(response.text)
    assert match is not None, response.text
    url = match[1]
    claims = verify_token(deps.settings, url.rsplit("/", 1)[1], purpose="media", now=time.time())
    return url, claims


async def claimed_call(
    deps: EngineDeps, script: FakeScript, response: httpx.Response, call_uuid: str
) -> tuple[FakeMedia, ClaimedCall]:
    match = STREAM_URL.search(response.text)
    assert match is not None, response.text
    claims = verify_token(deps.settings, match[1].rsplit("/", 1)[1], purpose="media", now=time.time())
    start = StreamStart(call_uuid, STREAM_ID, "00000000", "audio/x-mulaw", 8000)
    claimed = await claim_media(deps, claims, start)
    assert claimed is not None
    deps.providers = FakeProviders(script)
    return await FakeMedia.create(start), claimed


async def fake_call(
    deps: EngineDeps, script: FakeScript, *, call_uuid: str = CALL_UUID
) -> tuple[FakeMedia, ClaimedCall]:
    async with engine_client(deps) as client:
        response = await post_signed(client, "/plivo/answer", answer_form(call_uuid))
    return await claimed_call(deps, script, response, call_uuid)


async def outside_the_midnight_gap() -> None:
    local = datetime.now(ZoneInfo("Asia/Kolkata"))
    if (local.hour, local.minute) == (23, 59):
        await asyncio.sleep(60.5 - local.second)


async def outbound_fake_call(
    deps: EngineDeps,
    tenant: SeededTenant,
    script: FakeScript,
    *,
    before_dial: Callable[[UUID], Awaitable[None]] | None = None,
) -> tuple[FakeMedia, ClaimedCall]:
    await outside_the_midnight_gap()
    _, path = await outbound_dialing(deps, tenant, before_dial=before_dial, not_before=None)
    async with engine_client(deps) as client:
        response = await post_signed(client, path, outbound_answer_form(CALL_UUID, request_uuid=REQUEST_UUID))
    return await claimed_call(deps, script, response, CALL_UUID)


async def browser_call(
    deps: EngineDeps, compiled: CompiledCall, *, narrowband: bool = True
) -> tuple[ClaimedCall, WebRTCMedia, FakeBrowser]:
    """A claimed browser test call on an in-memory aiortc loopback pair, as the offer handler leaves it."""
    browser, offered_at = FakeBrowser(), deps.clock()
    call_id, tenant_id = compiled.call.id, compiled.call.tenant_id
    connection, answer = await deps.peers.open(await browser.offer(), call_id=call_id, ice_servers=[])
    await browser.accept(answer)
    async with tenant_tx(deps.db, tenant_id) as conn:
        media_started_at = await conn.scalar(
            insert(Call)
            .values(
                id=call_id,
                tenant_id=tenant_id,
                direction="web",
                status="in_progress",
                is_test=True,
                engine_replica=deps.settings.replica_id,
                request={"source": "test_call", "narrowband": narrowband},
                agent_version_id=compiled.versions.agent_version_id,
                agent_draft_revision=compiled.versions.agent_draft_revision,
                persona_version_id=compiled.versions.persona_version_id,
                answered_at=offered_at,
                media_started_at=func.now(),
                heartbeat_at=func.now(),
                latency={"webrtc_answer_ms": 0},
            )
            .returning(Call.media_started_at)
        )
        await conn.execute(
            insert(CallSnapshot).values(
                call_id=call_id,
                tenant_id=tenant_id,
                compiled=compiled.model_dump(mode="json"),
                config_hash=config_hash(compiled),
                plan_schema_version=compiled.plan_schema_version,
            )
        )
    assert media_started_at is not None
    claimed = ClaimedCall(call_id, tenant_id, None, compiled, None, media_started_at, offered_at, 0, None)
    return claimed, WebRTCMedia(connection, narrowband, WebRTCMeter()), browser
