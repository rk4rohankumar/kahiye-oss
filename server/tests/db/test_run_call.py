import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import psycopg
import pytest
import respx
from engine_harness import (
    CALL_UUID,
    SeededTenant,
    engine_client,
    engine_deps,
    engine_settings,
    fake_call,
    post_signed,
    seed_inbound_tenant,
)
from factories import PLIVO_AUTH_ID, ensure_bucket, heartbeat
from pipecat.frames.frames import Frame, TTSSpeakFrame
from pipecat.processors.frame_processor import FrameDirection
from pipecat_strict import PIPECAT_STRICT
from plivo_forms import hangup_form
from procrastinate.exceptions import ConnectorException
from sqlalchemy import select
from structlog.testing import capture_logs

import kahiye.engine.session as session
import kahiye.postcall.finalize as finalize
from kahiye.contracts import CompiledCall, config_hash
from kahiye.contracts.compiled import CompiledTurnProfile
from kahiye.core.db import create_engine, tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call, CallEvent, CallTurn
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeTTS, FakeTurn
from kahiye.engine.media import FakeMedia
from kahiye.engine.record import CallRecord
from kahiye.engine.session import CALL_HEARTBEAT_S, FAREWELL_DRAIN_S, FLUSH_S, OUTAGE_LIMIT_S, flush, run_call
from kahiye.engine.socket import ClaimedCall
from kahiye.telephony.plivo.applications import PLIVO_API_BASE

pytestmark = PIPECAT_STRICT
KMS = LocalKms(bytes(range(32)))
RECORDINGS = "kahiye-test-call-recordings"
CLIPS = Path(__file__).parents[1] / "fixtures" / "audio"
HANGUP = f"/v1/Account/{PLIVO_AUTH_ID}/Call/{CALL_UUID}/"


@pytest.fixture
async def deps(pg, minio):
    settings = engine_settings(pg, minio, bucket_recordings=RECORDINGS)
    ensure_bucket(settings, "recordings")
    async with engine_deps(settings) as deps:
        yield deps


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    await heartbeat(rw_engine, "local", cap=6)
    return await seed_inbound_tenant(rw_engine, KMS)


@pytest.fixture
def plivo():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.delete(HANGUP).respond(204)
        yield plivo


def clip(name: str) -> bytes:
    return (CLIPS / f"{name}.ulaw").read_bytes()


def short_opener(call: ClaimedCall) -> ClaimedCall:
    texts = call.compiled.fixed_texts["hi-IN"]
    short = {
        key: text.model_copy(update={"text": "ab"}) if key in ("disclosure", "greeting") else text
        for key, text in texts.items()
    }
    return replace(call, compiled=call.compiled.model_copy(update={"fixed_texts": {"hi-IN": short}}))


def with_idle_timeout(call: ClaimedCall, seconds: int) -> ClaimedCall:
    config = call.compiled.turn_profile.config
    silence = config.silence.model_copy(update={"idle_timeout_s": seconds})
    config = config.model_copy(update={"name": f"{config.name}+override", "silence": silence})
    profile = CompiledTurnProfile(name=config.name, version=config.version, config=config, hash=config_hash(config))
    return replace(call, compiled=call.compiled.model_copy(update={"turn_profile": profile}))


def with_max_duration(call: ClaimedCall, seconds: int) -> ClaimedCall:
    policies = call.compiled.policies
    limits = policies.limits.model_copy(update={"max_duration_s": seconds})
    compiled = call.compiled.model_copy(update={"policies": policies.model_copy(update={"limits": limits})})
    return replace(call, compiled=compiled)


async def the_call(engine, tenant: SeededTenant) -> Any:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        return (await conn.execute(select(Call))).one()


MEASURED = ("turn_timing", "barge_in", "media_rate_low", "node_enter", "llm.context_initial")


async def events(engine, tenant: SeededTenant) -> list[tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        rows = await conn.execute(select(CallEvent.type, CallEvent.payload).order_by(CallEvent.seq))
        return [tuple(row) for row in rows]


async def turns(engine, tenant: SeededTenant) -> list[tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        query = select(CallTurn.role, CallTurn.source, CallTurn.spoken_text, CallTurn.interrupted)
        return [tuple(row) for row in await conn.execute(query.order_by(CallTurn.seq))]


def conversation(rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    return [row for row in rows if row[2] != "ab"]


def call_events(rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    return [(kind, payload) for kind, payload in rows if not kind.startswith("disclosure_") and kind not in MEASURED]


def slots(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute("select release_reason from app.engine_slots").fetchall()


def jobs(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute("select task_name from procrastinate_jobs").fetchall()


async def speak(media: FakeMedia, *names: str, gap_s: float = 1.2) -> None:
    for name in names:
        await media.send_audio(clip(name))
        await media.send_silence(gap_s)


async def converse(deps, media: FakeMedia, call: ClaimedCall, caller) -> None:
    async with asyncio.timeout(30):
        await asyncio.gather(run_call(deps, media, short_opener(call)), caller())


async def test_caller_hangup_finalises_once_and_releases_the_slot(pg, rw_engine, deps, tenant, plivo):
    media, call = await fake_call(deps, FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("theek hai.")]))

    async def caller() -> None:
        await media.send_silence(1.0)
        await speak(media, "haan_bataiye", gap_s=2.5)
        await media.disconnect()

    await converse(deps, media, call, caller)
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.post_call_status) == ("ended", "callee_hangup", "pending")
    assert call_events(await events(rw_engine, tenant)) == [
        ("call_ended", {"ended_reason": "callee_hangup", "source": "engine"})
    ]
    assert slots(pg) == [("completed",)] and jobs(pg).count(("postcall",)) == 1
    assert plivo.routes[0].call_count == 1
    assert conversation(await turns(rw_engine, tenant)) == [
        ("user", "user", "haan bataiye", False),
        ("assistant", "llm", "theek hai.", False),
    ]


async def test_carrier_hangup_on_a_live_call_ends_as_carrier_error(pg, rw_engine, deps, tenant, plivo):
    media, call = await fake_call(deps, FakeScript())

    async def caller() -> None:
        await media.send_silence(1.0)
        form = hangup_form(CALL_UUID, HangupCauseCode="4590", HangupCause="MEDIA_ANCHORING")
        async with engine_client(deps) as client:
            assert (await post_signed(client, "/plivo/hangup", form)).status_code == 200
        await media.disconnect()

    await converse(deps, media, call, caller)
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.carrier_cause_code, row.post_call_status) == (
        "ended",
        "carrier_error",
        "4590",
        "pending",
    )
    assert call_events(await events(rw_engine, tenant)) == [
        ("call_ended", {"ended_reason": "carrier_error", "source": "engine"}),
        ("carrier_error", {"code": "4590", "detail": "anchoring"}),
    ]
    assert slots(pg) == [("completed",)] and jobs(pg).count(("postcall",)) == 1


async def test_end_call_speaks_the_farewell_and_ends_with_its_reason(rw_engine, deps, tenant, plivo):
    script = FakeScript(transcripts=["theek hai"], replies=[FakeTurn(tool=("end_call", {"reason": "goals_met"}))])
    media, call = await fake_call(deps, script)
    farewell = call.compiled.fixed_texts["hi-IN"]["farewell"].text

    async def caller() -> None:
        await media.send_silence(1.0)
        await speak(media, "theek_hai")
        async with asyncio.timeout(10):
            while not media.closed.is_set():
                await media.send_silence(0.2)

    await converse(deps, media, call, caller)
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason) == ("ended", "goals_met")
    assert call_events(await events(rw_engine, tenant)) == [
        ("tool_call", {"name": "end_call", "reason": "goals_met"}),
        ("call_ended", {"ended_reason": "goals_met", "source": "engine"}),
    ]
    assert (await turns(rw_engine, tenant))[-1] == ("assistant", "system", farewell, False)
    assert media.events("playAudio")


async def test_caller_hangup_during_the_farewell_keeps_the_end_call_reason(rw_engine, deps, tenant, plivo):
    script = FakeScript(transcripts=["theek hai"], replies=[FakeTurn(tool=("end_call", {"reason": "callee_request"}))])
    media, call = await fake_call(deps, script)

    async def caller() -> None:
        await media.send_silence(1.0)
        await speak(media, "theek_hai", gap_s=0.9)
        await media.disconnect()

    await converse(deps, media, call, caller)
    assert (await the_call(rw_engine, tenant)).ended_reason == "callee_request"


class LatchingTTS(FakeTTS):
    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TTSSpeakFrame):
            await self.pause_processing_frames()


class LatchingProviders(FakeProviders):
    def tts(self, compiled: CompiledCall) -> FakeTTS:
        pinned = compiled.language.pinned
        return LatchingTTS(voice=compiled.providers.tts[pinned].speaker, language=pinned)


async def test_a_latched_pipeline_is_hard_cancelled_and_the_call_still_ends(
    monkeypatch, rw_engine, deps, tenant, plivo
):
    monkeypatch.setattr(session, "FAREWELL_DRAIN_S", 1.0)
    monkeypatch.setattr(session, "HARD_STOP_S", 1.0)
    script = FakeScript(transcripts=["theek hai"], replies=[FakeTurn(tool=("end_call", {"reason": "goals_met"}))])
    media, call = await fake_call(deps, script)
    deps.providers = LatchingProviders(script)

    async def caller() -> None:
        await media.send_silence(1.0)
        await speak(media, "theek_hai")
        async with asyncio.timeout(10):
            while not media.closed.is_set():
                await media.send_silence(0.2)

    with capture_logs() as logs:
        await converse(deps, media, call, caller)
    ending = ("call_cancel", "pipeline_hard_cancelled", "pipeline_finished", "call_finished")
    assert [log["event"] for log in logs if log["event"] in ending] == list(ending)
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason) == ("ended", "goals_met")
    assert plivo.routes[0].call_count == 1


async def test_silence_ends_the_call(rw_engine, deps, tenant, plivo):
    media, call = await fake_call(deps, FakeScript())
    await converse(deps, media, with_idle_timeout(call, 2), lambda: media.send_silence(4))
    assert (await the_call(rw_engine, tenant)).ended_reason == "silence"


async def test_max_duration_ends_the_call(rw_engine, deps, tenant, plivo):
    media, call = await fake_call(deps, FakeScript())
    await converse(deps, media, with_max_duration(call, 3), lambda: media.send_silence(5))
    assert (await the_call(rw_engine, tenant)).ended_reason == "max_duration"


async def test_provider_failure_ends_with_provider_error(rw_engine, deps, tenant, plivo):
    script = FakeScript(transcripts=["haan"], replies=[FakeTurn(fail=True)], fallback_replies=[FakeTurn(fail=True)])
    media, call = await fake_call(deps, script)

    async def caller() -> None:
        await media.send_silence(1.0)
        await speak(media, "haan", gap_s=2.0)

    async with asyncio.timeout(10):
        await converse(deps, media, call, caller)
    assert (await the_call(rw_engine, tenant)).ended_reason == "provider_error"
    assert [kind for kind, _ in call_events(await events(rw_engine, tenant))] == [
        "provider_failover",
        "ttft_fallback",
        "error",
        "call_ended",
    ]


async def test_turns_and_events_are_flushed_during_the_call(monkeypatch, rw_engine, deps, tenant, plivo):
    monkeypatch.setattr(session, "FLUSH_S", 0.2)
    media, call = await fake_call(deps, FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("theek hai.")]))
    flushed: list[tuple[Any, ...]] = []

    async def caller() -> None:
        await media.send_silence(1.0)
        await speak(media, "haan_bataiye", gap_s=2.5)
        flushed.extend(await turns(rw_engine, tenant))
        await media.disconnect()

    await converse(deps, media, call, caller)
    assert [row[0] for row in conversation(flushed)] == ["user", "assistant"]
    assert (FLUSH_S, CALL_HEARTBEAT_S, FAREWELL_DRAIN_S, OUTAGE_LIMIT_S) == (5.0, 15.0, 6.0, 600.0)


async def test_flush_failures_keep_rows_for_the_next_tick(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript())
    record = CallRecord(started=0)
    record.add_turn("user", "user", "haan")
    record.add_event("tool_call", {"name": "end_call", "reason": "other"})
    closed = create_engine("postgresql://app_rw:unused@127.0.0.1:9/kahiye")
    with capture_logs() as logs:
        assert not await flush(replace(deps, db=closed), call, record)
    await closed.dispose()
    assert [log["event"] for log in logs] == ["call_flush_failed"]
    assert (len(record.turns), len(record.events)) == (1, 1)
    assert await flush(deps, call, record, heartbeat=True)
    assert await turns(rw_engine, tenant) == [("user", "user", "haan", False)]
    assert [kind for kind, _ in await events(rw_engine, tenant)] == ["tool_call"]
    assert (record.turns, record.events) == ([], [])
    await media.disconnect()


async def test_flush_replays_rows_whose_commit_was_lost(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript())
    record = CallRecord(started=0)
    record.add_turn("user", "user", "haan")
    record.add_event("tool_call", {"name": "end_call", "reason": "other"})
    written = record.drain()
    record.requeue(*written)
    assert await flush(deps, call, record)
    record.requeue(*written)
    record.add_turn("assistant", "llm", "theek hai.")
    record.add_event("error", {"kind": "provider", "message": "fake LLM failure"})
    with capture_logs() as logs:
        assert await flush(deps, call, record, heartbeat=True)
    assert "call_flush_failed" not in [log["event"] for log in logs]
    assert (record.turns, record.events) == ([], [])
    assert await turns(rw_engine, tenant) == [
        ("user", "user", "haan", False),
        ("assistant", "llm", "theek hai.", False),
    ]
    assert [kind for kind, _ in await events(rw_engine, tenant)] == ["tool_call", "error"]
    await media.disconnect()


async def test_finalise_writes_latency_and_usage_keys(rw_engine, deps, tenant, plivo):
    media, call = await fake_call(deps, FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("theek hai.")]))

    async def caller() -> None:
        await media.send_silence(1.0)
        await speak(media, "haan_bataiye", gap_s=2.5)
        await media.disconnect()

    await converse(deps, media, call, caller)
    row = await the_call(rw_engine, tenant)
    assert {"answer_webhook_ms", "ttfa_ms", "interruptions", "failovers", "turn_p50", "turn_p95"} <= set(row.latency)
    assert (row.latency["interruptions"], row.latency["failovers"]) == (0, 0)
    assert row.latency["ttfa_ms"] > row.latency["answer_webhook_ms"] >= 0
    assert 0 < row.latency["turn_p50"] <= row.latency["turn_p95"] < 1500
    assert {"llm_input_tokens", "llm_output_tokens", "tts_characters", "stt_seconds"} <= set(row.usage)


async def test_rest_hangup_failure_does_not_block_finalise(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript())
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.delete(HANGUP).respond(500, text="oops")
        with capture_logs() as logs:
            await converse(deps, media, call, media.disconnect)
    assert (await the_call(rw_engine, tenant)).ended_reason == "callee_hangup"
    assert "call_hangup_failed" in [log["event"] for log in logs]


async def test_the_first_end_reason_wins(deps, tenant):
    media, call = await fake_call(deps, FakeScript())
    call_session = session.CallSession(deps, media, call)

    assert call_session.end_with("goals_met") is True
    call_session.on_disconnected()
    call_session.on_idle()
    call_session.on_error("fake LLM failure")

    assert call_session.reason == "goals_met"
    for task in call_session.tasks:
        task.cancel()


async def test_postcall_defer_failure_is_logged_once_after_the_call_ends(
    pg, monkeypatch, rw_engine, deps, tenant, plivo
):
    async def defer_fails(*_: Any, **__: Any) -> None:
        raise ConnectorException("procrastinate down")

    monkeypatch.setattr(finalize, "defer_postcall", defer_fails)
    media, call = await fake_call(deps, FakeScript())
    with capture_logs() as logs:
        await converse(deps, media, call, media.disconnect)
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.post_call_status) == ("ended", "callee_hangup", "pending")
    assert slots(pg) == [("completed",)] and ("postcall",) not in jobs(pg)
    names = [log["event"] for log in logs]
    assert names.count("postcall_defer_failed") == 1 and "call_finish_failed" not in names
