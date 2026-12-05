import asyncio
import base64
import io
import struct
import wave
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import audioop
import pytest
import respx
from engine_harness import (
    CALL_UUID,
    SeededTenant,
    engine_deps,
    engine_settings,
    fake_call,
    outbound_fake_call,
    seed_outbound_tenant,
    with_profile,
)
from factories import PLIVO_AUTH_ID, ensure_bucket, heartbeat
from pipecat_strict import PIPECAT_STRICT
from sqlalchemy import select

from kahiye.contracts import FixedTextKey
from kahiye.contracts.compiled import PolicyOpening
from kahiye.contracts.turn_profile import OutboundOpener
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call, CallEvent, CallTurn
from kahiye.core.storage import audio_cache_key
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.engine.media import FakeMedia
from kahiye.engine.pipeline import CallHooks, build_call
from kahiye.engine.session import CallSession, opening_wait_s, run_call
from kahiye.engine.socket import ClaimedCall
from kahiye.outbound.outcomes import add_event
from kahiye.telephony.plivo.applications import PLIVO_API_BASE

pytestmark = PIPECAT_STRICT
KMS = LocalKms(bytes(range(32)))
CLIPS = Path(__file__).parents[2] / "fixtures" / "audio"
RECORDINGS = "kahiye-test-opener-recordings"
TONE = audioop.lin2ulaw(struct.pack("<16h", *([64] * 8 + [-64] * 8)), 2)
HELLO = (CLIPS / "haan.ulaw").read_bytes()


@pytest.fixture
async def deps(pg, minio):
    settings = engine_settings(pg, minio, bucket_recordings=RECORDINGS)
    for bucket in ("audio_cache", "recordings"):
        ensure_bucket(settings, bucket)
    async with engine_deps(settings) as deps:
        yield deps


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    await heartbeat(rw_engine, "local", cap=6)
    return await seed_outbound_tenant(rw_engine, KMS)


@pytest.fixture(autouse=True)
def plivo():
    with respx.mock(base_url=PLIVO_API_BASE, assert_all_called=False) as plivo:
        plivo.delete(f"/v1/Account/{PLIVO_AUTH_ID}/Call/{CALL_UUID}/").respond(204)
        yield plivo


async def with_tones(deps, tenant: SeededTenant, call: ClaimedCall, disclosure_s: float = 1.0) -> ClaimedCall:
    texts = call.compiled.fixed_texts["hi-IN"]
    tones: dict[FixedTextKey, float] = {"disclosure": disclosure_s, "greeting": 0.4}
    for name, seconds in tones.items():
        key = audio_cache_key(tenant.tenant_id, tenant.persona_version_id, f"{name}-opener")
        await asyncio.to_thread(
            deps.storage.put, "audio_cache", key, TONE * int(seconds * 500), content_type="audio/basic"
        )
        texts = texts | {name: texts[name].model_copy(update={"audio_key": key})}
    return replace(call, compiled=call.compiled.model_copy(update={"fixed_texts": {"hi-IN": texts}}))


def with_opener(call: ClaimedCall, opener: OutboundOpener) -> ClaimedCall:
    opening = PolicyOpening(mode=opener.mode, wait_s=opener.wait_s)
    policies = call.compiled.policies.model_copy(update={"opening": opening})
    return replace(call, compiled=call.compiled.model_copy(update={"policies": policies}))


async def converse(deps, media: FakeMedia, call: ClaimedCall, caller) -> None:
    async def caller_then_hang_up() -> None:
        await caller()
        await media.disconnect()

    async with asyncio.timeout(30):
        await asyncio.gather(run_call(deps, media, call), caller_then_hang_up())
    await asyncio.gather(*deps.background)


async def turns(engine, tenant: SeededTenant) -> list[tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        query = select(CallTurn.role, CallTurn.spoken_text, CallTurn.t_start_ms).order_by(CallTurn.seq)
        return [tuple(row) for row in await conn.execute(query)]


def disclosure_start_ms(rows: list[tuple[Any, ...]], call: ClaimedCall) -> int:
    disclosure = call.compiled.fixed_texts["hi-IN"]["disclosure"].text
    [start] = [t_start for role, text, t_start in rows if role == "assistant" and text == disclosure]
    return start


async def test_outbound_silent_callee_hears_the_disclosure_after_wait_s(rw_engine, deps, tenant):
    media, call = await outbound_fake_call(deps, tenant, FakeScript())
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        placed_at = (await conn.execute(select(Call.placed_at))).scalar_one()
    assert placed_at is not None and abs(datetime.now(UTC) - placed_at) < timedelta(minutes=1)
    call = await with_tones(deps, tenant, call)
    assert (call.compiled.call.direction, opening_wait_s(call.compiled)) == ("outbound", 1.5)
    await converse(deps, media, call, lambda: media.send_silence(3.0))
    assert 1500 <= disclosure_start_ms(await turns(rw_engine, tenant), call) <= 2300


async def test_outbound_hello_ends_the_wait_early(rw_engine, deps, tenant):
    media, call = await outbound_fake_call(deps, tenant, FakeScript(transcripts=["haan"]))
    call = await with_tones(deps, tenant, call)

    async def caller() -> None:
        await media.send_silence(0.2)
        await media.send_audio(HELLO)
        await media.send_silence(3.0)

    await converse(deps, media, call, caller)
    rows = await turns(rw_engine, tenant)
    started = disclosure_start_ms(rows, call)
    [(_, _, hello_start)] = [row for row in rows if row[0] == "user"]
    assert hello_start + 700 <= started < 1500


async def test_outbound_recording_starts_at_the_disclosure(rw_engine, deps, tenant):
    media, call = await outbound_fake_call(deps, tenant, FakeScript(transcripts=["haan"]))
    call = await with_tones(deps, tenant, call)

    async def caller() -> None:
        await media.send_silence(0.2)
        await media.send_audio(HELLO)
        await media.send_silence(3.0)

    await converse(deps, media, call, caller)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        key = (await conn.execute(select(Call.recording_key))).scalar_one()
    with wave.open(io.BytesIO(deps.storage.get("recordings", key))) as reader:
        frames = reader.readframes(reader.getnframes())
    user, bot = audioop.tomono(frames, 2, 1, 0), audioop.tomono(frames, 2, 0, 1)
    assert struct.unpack("<h", bot[:2])[0] == struct.unpack("<h", audioop.ulaw2lin(TONE[:1], 2))[0]
    assert audioop.max(user, 2) < 16


async def until_quiet(media: FakeMedia) -> None:
    count = -1
    async with asyncio.timeout(10):
        while count != len(media.events("playAudio")):
            count = len(media.events("playAudio"))
            await media.send_silence(0.6)


async def hello_then_reply(media: FakeMedia, script: FakeScript) -> None:
    await media.send_silence(0.2)
    await media.send_audio(HELLO)
    for _ in range(50):
        if script.requests:
            break
        await media.send_silence(0.1)
    await until_quiet(media)


async def test_hello_during_the_wait_gets_no_reply_of_its_own(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan", "haan bataiye"], replies=[FakeTurn("ji, boliye.")])
    media, call = await outbound_fake_call(deps, tenant, script)
    call = await with_tones(deps, tenant, call)

    async def caller() -> None:
        await media.send_silence(0.2)
        await media.send_audio(HELLO)
        await until_quiet(media)
        await media.send_audio((CLIPS / "haan_bataiye.ulaw").read_bytes())
        for _ in range(50):
            if script.requests:
                break
            await media.send_silence(0.1)
        await until_quiet(media)

    await converse(deps, media, call, caller)
    rows = [(role, text) for role, text, _ in sorted(await turns(rw_engine, tenant), key=lambda row: row[2])]
    texts = call.compiled.fixed_texts["hi-IN"]
    assert rows == [
        ("user", "haan"),
        ("assistant", texts["disclosure"].text),
        ("assistant", texts["greeting"].text),
        ("user", "haan bataiye"),
        ("assistant", "ji, boliye."),
    ]
    [request] = script.requests
    assert [m["content"] for m in request.messages if m["role"] == "user"][-2:] == ["haan", "haan bataiye"]
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        dropped = (await conn.execute(select(CallEvent.payload).where(CallEvent.type == "opener_gate_dropped"))).all()
    assert [row[0] for row in dropped] == [{"count": 1}]
    played = b"".join(base64.b64decode(event["media"]["payload"]) for event in media.events("playAudio"))
    assert TONE * 500 in played
    assert media.serializer.barge_ins == 0


async def test_wait_for_user_waits_up_to_wait_s_from_policies(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript())
    call = with_opener(await with_tones(deps, tenant, call), OutboundOpener(mode="wait_for_user", wait_s=1.0))
    assert (call.compiled.call.direction, opening_wait_s(call.compiled)) == ("inbound", 1.0)
    await converse(deps, media, call, lambda: media.send_silence(2.5))
    assert 1000 <= disclosure_start_ms(await turns(rw_engine, tenant), call) <= 1800


@pytest.mark.parametrize("clear", [None, False])
async def test_the_hello_that_ends_the_wait_never_clears_the_disclosure(deps, tenant, clear):
    script = FakeScript(transcripts=["haan"], replies=[FakeTurn("ji, boliye.")])
    media, call = await outbound_fake_call(deps, tenant, script)
    config = call.compiled.turn_profile.config
    barge_in = config.barge_in.model_copy(update={"clear_during_non_interruptible": clear})
    call = with_profile(await with_tones(deps, tenant, call), config.model_copy(update={"barge_in": barge_in}))
    await converse(deps, media, call, lambda: hello_then_reply(media, script))
    played = b"".join(base64.b64decode(event["media"]["payload"]) for event in media.events("playAudio"))
    assert TONE * 500 in played
    events = [message["event"] for message in media.sent if message["event"] in ("playAudio", "clearAudio")]
    assert events.count("clearAudio") == 1
    assert events.index("clearAudio") < events.index("playAudio")


async def test_opener_records_no_disclosure_when_the_call_ended_during_the_wait(deps, tenant):
    media, call = await outbound_fake_call(deps, tenant, FakeScript())
    call = with_opener(await with_tones(deps, tenant, call), OutboundOpener(mode="wait_for_user", wait_s=0.1))
    call_session = CallSession(deps, media, call)
    hooks = CallHooks(
        call_session.on_connected,
        call_session.end_call,
        call_session.on_disconnected,
        call_session.on_idle,
        call_session.degrade,
        call_session.play_filler,
    )
    call_session.handle = build_call(call.compiled, media, deps.providers, call_session.record, hooks)
    call_session.on_disconnected()
    async with asyncio.timeout(10):
        await call_session.opener()
    events = [event.type for event in call_session.record.events]
    assert (call_session.record.turns, events, media.events("playAudio")) == ([], ["node_enter"], [])


async def test_agent_first_plays_at_once_on_inbound_and_outbound(rw_engine, deps, tenant):
    media, call = await outbound_fake_call(deps, tenant, FakeScript())
    call = with_opener(await with_tones(deps, tenant, call), OutboundOpener(mode="agent_first", wait_s=1.5))
    assert opening_wait_s(call.compiled) is None
    await converse(deps, media, call, lambda: media.send_silence(2.0))
    assert disclosure_start_ms(await turns(rw_engine, tenant), call) < 800


async def test_inbound_still_opens_agent_first(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript())
    call = await with_tones(deps, tenant, call)
    assert (call.compiled.call.direction, opening_wait_s(call.compiled)) == ("inbound", None)
    await converse(deps, media, call, lambda: media.send_silence(2.0))
    assert disclosure_start_ms(await turns(rw_engine, tenant), call) < 800


class SlowSpeech:
    def __init__(self, speech) -> None:
        self.speech = speech

    async def synthesise(self, text: str, locale: str, voice) -> bytes:
        await asyncio.sleep(3.0)
        return await self.speech.synthesise(text, locale, voice)


async def test_agent_first_hello_before_a_cache_miss_disclosure_gets_no_reply_of_its_own(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji, boliye.")])
    media, call = await fake_call(deps, script)
    assert (call.compiled.call.direction, opening_wait_s(call.compiled)) == ("inbound", None)
    assert call.compiled.fixed_texts["hi-IN"]["disclosure"].audio_key is None

    async def caller() -> None:
        await media.send_audio((CLIPS / "haan_bataiye.ulaw").read_bytes())
        async with asyncio.timeout(10):
            while not media.events("playAudio"):
                await media.send_silence(0.2)
        await until_quiet(media)

    await converse(replace(deps, speech=SlowSpeech(deps.speech)), media, call, caller)
    assert [request.messages[-1]["content"] for request in script.requests] == []
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        rows = (await conn.execute(select(CallEvent.type, CallEvent.payload).order_by(CallEvent.seq))).all()
    types = [kind for kind, _ in rows]
    assert types.index("disclosure_cache_miss") < types.index("disclosure_played")
    assert [payload for kind, payload in rows if kind == "opener_gate_dropped"] == [{"count": 1}]
    texts = [(role, text) for role, text, _ in sorted(await turns(rw_engine, tenant), key=lambda row: row[2])]
    assert texts[:2] == [("user", "haan bataiye"), ("assistant", call.compiled.fixed_texts["hi-IN"]["disclosure"].text)]


async def test_requeued_intent_that_connects_keeps_every_engine_event(rw_engine, deps, tenant):
    async def rejected_once(call_id: UUID) -> None:
        async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
            payload = {"attempt": 1, "request_uuid": None, "call_uuid": None}
            await add_event(conn, call_id, tenant.tenant_id, "carrier_concurrency_rejected", payload)

    media, call = await outbound_fake_call(deps, tenant, FakeScript(), before_dial=rejected_once)
    call = await with_tones(deps, tenant, call)
    await converse(deps, media, call, lambda: media.send_silence(3.0))
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        events = [
            tuple(row) for row in await conn.execute(select(CallEvent.seq, CallEvent.type).order_by(CallEvent.seq))
        ]
        status = (await conn.execute(select(Call.status))).scalar_one()
    types = [type_ for _, type_ in events]
    assert types[:3] == ["carrier_concurrency_rejected", "node_enter", "disclosure_played"]
    assert [seq for seq, _ in events] == list(range(1, len(events) + 1))
    assert (types.count("call_ended"), types[-1], status) == (1, "call_ended", "ended")


async def test_a_call_that_ends_before_the_disclosure_keeps_no_recording(rw_engine, deps, tenant):
    media, call = await outbound_fake_call(deps, tenant, FakeScript(transcripts=["haan"]))
    call = with_opener(await with_tones(deps, tenant, call), OutboundOpener(mode="wait_for_user", wait_s=3.0))

    async def caller() -> None:
        await media.send_audio(TONE * 500)
        await media.send_silence(0.5)

    await converse(deps, media, call, caller)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        row = (await conn.execute(select(Call.recording_status, Call.recording_key))).one()
        types = (await conn.execute(select(CallEvent.type))).scalars().all()
    assert tuple(row) == ("none", None) and "disclosure_played" not in types
    assert "recording_discarded" in types and media.events("playAudio") == []


async def test_a_hangup_during_the_disclosure_keeps_no_recording(rw_engine, deps, tenant):
    media, call = await outbound_fake_call(deps, tenant, FakeScript())
    call = await with_tones(deps, tenant, call, disclosure_s=4.0)
    call = with_opener(call, OutboundOpener(mode="agent_first", wait_s=0.0))
    await converse(deps, media, call, lambda: media.send_silence(1.0))
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        row = (await conn.execute(select(Call.recording_status, Call.recording_key))).one()
        events = (await conn.execute(select(CallEvent.type, CallEvent.payload))).all()
    assert tuple(row) == ("none", None)
    assert ("recording_discarded", {"reason": "no_disclosure"}) in [tuple(event) for event in events]
