import asyncio
import functools
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

import numpy as np
import procrastinate
import psycopg
import pytest
import respx
from api_harness import ApiClient, Browser, make_api_deps, sign_in
from browser_sim import RATE, FakeBrowser, clip, tone
from engine_harness import engine_deps, engine_settings
from factories import ensure_bucket
from live_server import serve
from pipecat.frames.frames import Frame
from pipecat_strict import PIPECAT_STRICT
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from kahiye.api.app import create_app as create_api_app
from kahiye.contracts import CompiledCall
from kahiye.core.kms import LocalKms
from kahiye.engine.app import create_app as create_engine_app
from kahiye.engine.deps import EngineDeps
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeSTT, FakeTurn
from kahiye.engine.replica import replica_running
from kahiye.jobs import app as jobs_app
from kahiye.tenants.integrations import create_webhook_integration
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings

pytestmark = PIPECAT_STRICT
CSRF_KEY = "AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA="
RECORDINGS = "kahiye-test-fake-browser-recordings"
CONNECT_BUDGET_S = 3.0
NARROW_LIMIT_HZ = 4000
PROBE_HZ = 6000
PLIVO_HOST = r"(^|\.)plivo\.com$"
KMS = LocalKms(bytes(range(32)))
HOOK_URL = "https://hooks.example.test/kahiye"
FRONT_DESK = {"label": "Front desk", "e164": "+919000000005", "hours": "24x7"}
TEST_BUDGET_S = 120.0
NARROWBAND_HOLD_MS = 150


class HeardProviders(FakeProviders):
    """Fake providers whose STT keeps every PCM chunk the pipeline hands it."""

    def __init__(self, script: FakeScript) -> None:
        super().__init__(script)
        self.heard: list[bytes] = []
        self.stt_rate = 0

    def stt(self, compiled: CompiledCall) -> FakeSTT:
        stt = super().stt(compiled)
        transcribe = stt.run_stt

        async def run_stt(audio: bytes) -> AsyncGenerator[Frame | None]:
            self.heard.append(audio)
            self.stt_rate = stt.sample_rate
            async for frame in transcribe(audio):
                yield frame

        vars(stt)["run_stt"] = run_stt
        return stt


@dataclass
class Stack:
    api: ApiClient
    engine: EngineDeps
    engine_url: str
    tenant: TenantIds
    editor: Browser
    plivo: respx.Route

    def use(self, providers: FakeProviders) -> None:
        self.engine.providers = providers


async def web_tenant(rw_engine, recording: Literal["on", "off"]) -> TenantIds:
    return await create_tenant(
        rw_engine,
        slug=f"t{uuid4().hex[:10]}",
        legal_name="Demo",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(recording_default=recording),
    )


@pytest.fixture
def recording() -> Literal["on", "off"]:
    return "off"


@pytest.fixture
async def stack(pg, minio, rw_engine, auth_engine, recording) -> AsyncIterator[Stack]:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as http:
        http.route(host="127.0.0.1").pass_through()
        plivo = http.route(host__regex=PLIVO_HOST).mock(side_effect=AssertionError("a test call reached Plivo"))
        async with AsyncExitStack() as stack:
            settings = engine_settings(pg, minio, webrtc_ice_servers="none", bucket_recordings=RECORDINGS)
            for bucket in ("audio_cache", "recordings"):
                ensure_bucket(settings, bucket)
            engine = await stack.enter_async_context(engine_deps(settings))
            await stack.enter_async_context(replica_running(engine))
            port = await stack.enter_async_context(serve(create_engine_app(settings, deps=engine)))
            await until(lambda: engine.replica.state == "ready")
            connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
            api_jobs = await stack.enter_async_context(jobs_app.with_connector(connector).open_async())
            api_settings = engine_settings(pg, csrf_key=CSRF_KEY, auth_database_url=pg.app_auth_dsn, engine_port=port)
            api_deps = make_api_deps(
                pg, rw_engine, auth_engine, api_jobs, settings=api_settings, clock=lambda: datetime.now(UTC)
            )
            api_port = await stack.enter_async_context(serve(create_api_app(api_settings, deps=api_deps)))
            api = await stack.enter_async_context(ApiClient(base_url=f"http://127.0.0.1:{api_port}", timeout=10.0))
            api.deps = api_deps
            tenant = await web_tenant(rw_engine, recording)
            await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=HOOK_URL, events=["call.escalated"])
            editor = await sign_in(
                api,
                auth_engine,
                rw_engine,
                email=f"e{uuid4().hex[:8]}@x.test",
                role="editor",
                tenant_id=tenant.tenant_id,
            )
            yield Stack(api, engine, f"http://127.0.0.1:{port}", tenant, editor, plivo)
    assert plivo.call_count == 0


async def until(check: Callable[[], Any], timeout_s: float = 10.0) -> None:
    async with asyncio.timeout(timeout_s):
        while True:
            if check():
                return
            await asyncio.sleep(0.05)


async def until_db(pg, query: str, *args: Any, timeout_s: float = 15.0) -> list[tuple[Any, ...]]:
    async with asyncio.timeout(timeout_s):
        while True:
            if found := rows(pg, query, *args):
                return found
            await asyncio.sleep(0.1)


def bounded[**P](test: Callable[P, Awaitable[None]]) -> Callable[P, Awaitable[None]]:
    """Fail a hung WebRTC test after TEST_BUDGET_S instead of stalling CI."""

    @functools.wraps(test)
    async def run(*args: P.args, **kwargs: P.kwargs) -> None:
        async with asyncio.timeout(TEST_BUDGET_S):
            await test(*args, **kwargs)

    return run


def patch_draft(pg, agent_id: UUID, **config: Any) -> None:
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute("update app.agents set draft_config = draft_config || %s where id = %s", (Jsonb(config), agent_id))


def rows(pg, query: str, *args: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


def call_row(pg, call_id: UUID) -> dict[str, Any]:
    columns = (
        "status, ended_reason, is_test, direction, ended_at, latency, recording_status, recording_key,"
        " agent_version_id, agent_draft_revision, next_action, request"
    )
    with psycopg.connect(pg.superuser_dsn) as conn, conn.cursor(row_factory=dict_row) as cur:
        found = cur.execute(f"select {columns} from app.calls where id = %s", (call_id,)).fetchone()  # noqa: S608
    assert found is not None
    return found


async def started_call(stack: Stack, browser: FakeBrowser, **body: Any) -> UUID:
    started = await browser.start(
        stack.api, stack.editor.headers(True), {"agent_id": str(stack.tenant.agent_id)} | body
    )
    await browser.connect(stack.engine_url, started.offer_url, origin=str(stack.engine.settings.app_origin))
    return started.call_id


async def disclosure_heard(browser: FakeBrowser) -> None:
    """The agent's opening: at least 1 s of audio, then 0.6 s of quiet."""
    await until(lambda: browser.received_audio_s() >= 1.0, timeout_s=5.0)
    await until(lambda: browser.quiet_for_s() >= 0.6, timeout_s=20.0)


async def ended(pg, call_id: UUID) -> dict[str, Any]:
    await until_db(pg, "select 1 from app.calls where id = %s and status = 'ended'", call_id)
    return call_row(pg, call_id)


def postcall_jobs(pg, call_id: UUID) -> int:
    query = "select count(*) from procrastinate_jobs where task_name = 'postcall' and args->>'call_id' = %s"
    [(count,)] = rows(pg, query, str(call_id))
    return count


def slot_reason(pg, call_id: UUID) -> list[tuple[Any, ...]]:
    return rows(pg, "select release_reason from app.engine_slots where call_id = %s", call_id)


def energy_above(pcm: bytes, rate: int, limit_hz: float) -> float:
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)
    power = np.abs(np.fft.rfft(samples)) ** 2
    freqs = np.fft.rfftfreq(len(samples), 1 / rate)
    return float(power[freqs > limit_hz].sum() / max(power.sum(), 1.0))


async def heard_probe(stack: Stack, *, narrowband: bool | None) -> float:
    providers = HeardProviders(FakeScript(transcripts=["haan ji"], replies=[FakeTurn("ji.")]))
    stack.use(providers)
    browser = FakeBrowser()
    try:
        await started_call(stack, browser, **({} if narrowband is None else {"narrowband": narrowband}))
        await disclosure_heard(browser)
        before = len(providers.heard)
        await browser.say(tone(PROBE_HZ, 1.0))
        await until(lambda: len(providers.heard) > before + 25)
        probe = b"".join(providers.heard[before:])
    finally:
        await browser.close()
    assert providers.stt_rate > 2 * PROBE_HZ, "the STT rate must be able to carry the probe"
    return energy_above(probe, providers.stt_rate, NARROW_LIMIT_HZ)


@bounded
async def test_draft_test_call_end_to_end(pg, stack):
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji, bataiye.")])
    stack.use(FakeProviders(script))
    browser = FakeBrowser()
    try:
        call_id = await started_call(stack, browser)
        assert browser.posted_at is not None and browser.connected_at is not None
        assert browser.connected_at - browser.posted_at < CONNECT_BUDGET_S
        assert browser.allowed_origin == str(stack.engine.settings.app_origin)
        await disclosure_heard(browser)
        await browser.say(clip("haan_bataiye"))
        await browser.say(np.zeros(RATE, dtype=np.int16))
        await until(lambda: bool(script.requests), timeout_s=10.0)
    finally:
        await browser.close()
    row = await ended(pg, call_id)
    assert (row["status"], row["ended_reason"], row["is_test"], row["direction"]) == (
        "ended",
        "callee_hangup",
        True,
        "web",
    )
    assert row["agent_draft_revision"] is not None
    assert row["request"]["narrowband"] is True
    latency = row["latency"]
    assert "interruptions" not in latency and "media_in_per_s_p5" not in latency
    assert latency["webrtc_answer_ms"] >= 0
    assert browser.offered_at is not None and browser.first_audio_at is not None
    heard_ms = (browser.first_audio_at - browser.offered_at) * 1000
    assert 0 <= latency["ttfa_ms"] <= heard_ms + NARROWBAND_HOLD_MS
    users = rows(pg, "select spoken_text from app.call_turns where call_id = %s and role = 'user'", call_id)
    assert len(users) >= 1 and users[0] == ("haan bataiye",)
    await until_db(pg, "select 1 from app.engine_slots where call_id = %s and release_reason is not null", call_id)
    assert slot_reason(pg, call_id) == [("completed",)]
    assert postcall_jobs(pg, call_id) == 1
    assert rows(pg, "select id from app.webhook_deliveries") == []
    assert rows(pg, "select id from app.dnc_entries") == []
    assert stack.plivo.call_count == 0


@bounded
async def test_closing_the_peer_without_end_finalises_once_and_releases_the_slot(pg, stack):
    stack.use(FakeProviders(FakeScript()))
    browser = FakeBrowser()
    try:
        call_id = await started_call(stack, browser)
        await until(lambda: browser.received_audio_s() > 0.2, timeout_s=5.0)
    finally:
        await browser.close()
    row = await ended(pg, call_id)
    assert row["ended_reason"] == "callee_hangup"
    await until_db(pg, "select 1 from app.engine_slots where call_id = %s and release_reason is not null", call_id)
    first_end = row["ended_at"]
    await asyncio.sleep(2.0)
    assert call_row(pg, call_id)["ended_at"] == first_end
    assert postcall_jobs(pg, call_id) == 1
    assert rows(pg, "select count(*) from app.call_events where call_id = %s and type = 'call_ended'", call_id) == [
        (1,)
    ]
    assert slot_reason(pg, call_id) == [("completed",)]
    assert browser.pc_id is not None
    await until(lambda: stack.engine.peers.call_of(browser.pc_id) is None)


@bounded
async def test_narrowband_off_reaches_stt_unfiltered(stack):
    assert await heard_probe(stack, narrowband=False) > 0.5
    assert await heard_probe(stack, narrowband=True) < 0.05


@bounded
async def test_narrowband_is_on_by_default(stack):
    assert await heard_probe(stack, narrowband=None) < 0.05


@bounded
async def test_published_test_call_runs_the_version(pg, stack):
    stack.use(FakeProviders(FakeScript()))
    browser = FakeBrowser()
    try:
        call_id = await started_call(stack, browser, draft=False)
        await until(lambda: browser.received_audio_s() > 0.2, timeout_s=5.0)
    finally:
        await browser.close()
    row = await ended(pg, call_id)
    current = rows(pg, "select current_version_id from app.agents where id = %s", stack.tenant.agent_id)
    assert current == [(stack.tenant.agent_version_id,)]
    assert (row["agent_version_id"], row["agent_draft_revision"]) == (stack.tenant.agent_version_id, None)
    snapshot = rows(
        pg, "select compiled->'versions'->>'agent_version_id' from app.call_snapshots where call_id = %s", call_id
    )
    assert snapshot == [(str(stack.tenant.agent_version_id),)]


@pytest.mark.parametrize("recording", ["on"])
@bounded
async def test_recording_on_keeps_an_is_test_recording(pg, stack, recording):
    stack.use(FakeProviders(FakeScript()))
    browser = FakeBrowser()
    try:
        call_id = await started_call(stack, browser)
        await disclosure_heard(browser)
    finally:
        await browser.close()
    await until_db(pg, "select 1 from app.calls where id = %s and recording_status = 'uploaded'", call_id)
    row = call_row(pg, call_id)
    assert (row["status"], row["is_test"]) == ("ended", True)
    head = stack.engine.storage.client.head_object(Bucket=RECORDINGS, Key=row["recording_key"])
    assert head["ContentLength"] > 44


SIMULATED = {
    "transfer": (
        {"transfer": {"targets": [FRONT_DESK]}, "tools": {"builtins": {"transfer_to_human": True}}},
        FakeTurn(tool=("transfer_to_human", {"target": "Front desk"})),
        "transfer",
        ("transfer", {"target": "Front desk", "outcome": "simulated", "status_code": None}),
    ),
    "escalated": (
        {"escalation": {"enabled": True, "warm_transfer": True}},
        FakeTurn(tool=("escalate", {"reason": "pain"})),
        "escalated",
        None,
    ),
    "opt_out": ({}, FakeTurn(tool=("opt_out", {})), "opt_out", ("dnc_skipped", {"reason": "test_call"})),
}


@pytest.mark.parametrize("action", list(SIMULATED))
@bounded
async def test_carrier_actions_are_simulated_without_side_effects(pg, stack, action):
    config, turn, reason, event = SIMULATED[action]
    patch_draft(pg, stack.tenant.agent_id, **config)
    stack.use(FakeProviders(FakeScript(transcripts=["haan bataiye"], replies=[turn])))
    browser = FakeBrowser()
    try:
        call_id = await started_call(stack, browser)
        await disclosure_heard(browser)
        await browser.say(clip("haan_bataiye"))
        await browser.say(np.zeros(RATE, dtype=np.int16))
        row = await ended(pg, call_id)
    finally:
        await browser.close()
    assert (row["ended_reason"], row["next_action"], row["is_test"]) == (reason, None, True)
    if event is not None:
        kind, payload = event
        assert rows(pg, "select payload from app.call_events where call_id = %s and type = %s", call_id, kind) == [
            (payload,)
        ]
    assert rows(pg, "select count(*) from app.integrations where kind = 'webhook'") == [(1,)]
    assert rows(pg, "select id from app.webhook_deliveries") == []
    assert rows(pg, "select id from app.dnc_entries") == []
    assert rows(pg, "select count(*) from app.call_events where call_id = %s and type = 'stream_stop'", call_id) == [
        (0,)
    ]
    assert stack.plivo.call_count == 0
