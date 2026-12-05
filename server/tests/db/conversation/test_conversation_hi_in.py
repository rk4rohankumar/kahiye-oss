import asyncio
import base64
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import audioop
import pytest
import respx
from compile_fixtures import profile
from engine_harness import (
    CALL_UUID,
    SEEDED_PROFILES,
    SeededTenant,
    engine_deps,
    engine_settings,
    fake_call,
    seed_inbound_tenant,
    stop_timeout_s,
    with_profile,
)
from factories import PLIVO_AUTH_ID, ensure_bucket, heartbeat
from pipecat_strict import PIPECAT_STRICT
from sqlalchemy import select

from kahiye.audio.speech import FAKE_PERIOD
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call, CallEvent, CallTurn
from kahiye.core.storage import audio_cache_key
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.engine.media import FakeMedia
from kahiye.engine.session import run_call
from kahiye.engine.socket import ClaimedCall
from kahiye.telephony.plivo.applications import PLIVO_API_BASE

pytestmark = PIPECAT_STRICT
KMS = LocalKms(bytes(range(32)))
CLIPS = Path(__file__).parents[2] / "fixtures" / "audio"
RECORDINGS = "kahiye-test-conversation-recordings"
LONG_REPLY = "pehli baat yeh hai. doosri baat yeh hai. teesri baat yeh hai. chauthi baat yeh hai."
TONE = audioop.lin2ulaw(FAKE_PERIOD, 2)
SHORT_REPLIES = (("haan", "haan"), ("ji", "ji"), ("theek_hai", "theek hai"), ("haan_bataiye", "haan bataiye"))
NO_LOCAL_VAD_STOP = (
    "Silero never reaches SPEAKING on this clip at {vad}, so no VADUserStoppedSpeakingFrame reaches the STT, "
    "Sarvam (manual endpointing) never finalises, and FakeLLM is never asked"
)
XFAIL: dict[tuple[str, str], str] = {
    (name, clip_name): NO_LOCAL_VAD_STOP.format(vad=vad)
    for name, vad in (("pstn_a", "0.7 / 0.3 / 0.2 / 0.6"), ("pstn_b", "0.7 / 0.4 / 0.2 / 0.0"))
    for clip_name, _ in SHORT_REPLIES
}


def short_reply_cases() -> list[Any]:
    return [
        pytest.param(
            name,
            clip_name,
            text,
            id=f"{name}-{clip_name}",
            marks=[pytest.mark.xfail(strict=True, reason=XFAIL[name, clip_name])] if (name, clip_name) in XFAIL else [],
        )
        for name in SEEDED_PROFILES
        for clip_name, text in SHORT_REPLIES
    ]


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
    return await seed_inbound_tenant(rw_engine, KMS)


@pytest.fixture(autouse=True)
def plivo():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.delete(f"/v1/Account/{PLIVO_AUTH_ID}/Call/{CALL_UUID}/").respond(204)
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


async def cached_disclosure(deps, tenant: SeededTenant, call: ClaimedCall, seconds: float) -> ClaimedCall:
    key = audio_cache_key(tenant.tenant_id, tenant.persona_version_id, "disclosure-conversation")
    await asyncio.to_thread(deps.storage.put, "audio_cache", key, TONE * int(seconds * 500), content_type="audio/basic")
    texts = call.compiled.fixed_texts["hi-IN"]
    texts = texts | {
        "disclosure": texts["disclosure"].model_copy(update={"audio_key": key}),
        "greeting": texts["greeting"].model_copy(update={"text": "ab"}),
    }
    return replace(call, compiled=call.compiled.model_copy(update={"fixed_texts": {"hi-IN": texts}}))


def played(media: FakeMedia) -> int:
    return len(media.events("playAudio"))


def played_audio(media: FakeMedia) -> bytes:
    return b"".join(base64.b64decode(event["media"]["payload"]) for event in media.events("playAudio"))


def played_s(media: FakeMedia) -> float:
    return len(played_audio(media)) / 8000


def cleared(media: FakeMedia) -> int:
    return len(media.events("clearAudio"))


async def next_clear_audio(media: FakeMedia, after: int) -> float:
    for _ in range(1000):
        if cleared(media) > after:
            break
        await asyncio.sleep(0.01)
    return time.monotonic()


async def until_playing(media: FakeMedia, after: int) -> None:
    async with asyncio.timeout(5):
        while played(media) <= after:
            await media.send_silence(0.1)


async def until_quiet(media: FakeMedia, quiet_s: float = 0.6) -> None:
    count = -1
    async with asyncio.timeout(15):
        while count != played(media):
            count = played(media)
            await media.send_silence(quiet_s)


async def say(media: FakeMedia, name: str) -> None:
    await media.send_audio(clip(name))
    await media.send_silence(0.8)


async def converse(deps, media: FakeMedia, call: ClaimedCall, caller) -> None:
    async def caller_then_hang_up() -> None:
        await media.send_silence(0.6)
        await caller()
        await media.disconnect()

    async with asyncio.timeout(40):
        await asyncio.gather(run_call(deps, media, call), caller_then_hang_up())
    await asyncio.gather(*deps.background)


async def turns(engine, tenant: SeededTenant) -> list[tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        query = select(CallTurn.role, CallTurn.source, CallTurn.spoken_text, CallTurn.interrupted)
        rows = await conn.execute(query.order_by(CallTurn.seq))
        return [tuple(row) for row in rows if row.spoken_text != "ab"]


def user_messages(script: FakeScript) -> list[str]:
    return [message["content"] for message in script.requests[-1].messages if message["role"] == "user"]


@pytest.mark.parametrize(("profile_name", "name", "text"), short_reply_cases())
async def test_short_hindi_replies_end_their_turn(rw_engine, deps, tenant, profile_name, name, text):
    script = FakeScript(transcripts=[text], replies=[FakeTurn("ji.")])
    media, call = await fake_call(deps, script)
    config = profile(profile_name)

    async def caller() -> None:
        await say(media, name)
        await until_quiet(media, stop_timeout_s(config) + 0.6)

    await converse(deps, media, with_profile(short_opener(call), config), caller)
    [final], [request] = script.finals, script.requests
    assert 0 <= request.at - final <= stop_timeout_s(config) + 0.3
    assert user_messages(script) == ["<call connected>", text]
    assert await turns(rw_engine, tenant) == [("user", "user", text, False), ("assistant", "llm", "ji.", False)]


async def test_manual_endpointing_finalises_on_the_local_vad_stop_end_to_end(rw_engine, deps, tenant):
    # ruko_ruko is the one clip a cold Silero reaches SPEAKING on through the transport's resampler, so it drives
    # Sarvam-style manual endpointing from the aggregator's VAD stop, upstream through the STT switcher, to the LLM.
    script = FakeScript(transcripts=["ruko ruko ek minat"], replies=[FakeTurn("ji.")])
    media, call = await fake_call(deps, script)
    config = profile("pstn_b")

    async def caller() -> None:
        await say(media, "ruko_ruko")
        await until_quiet(media, stop_timeout_s(config) + 0.6)

    await converse(deps, media, with_profile(short_opener(call), config), caller)
    [final], [request] = script.finals, script.requests
    assert 0 <= request.at - final <= stop_timeout_s(config) + 0.3
    assert user_messages(script) == ["<call connected>", "ruko ruko ek minat"]
    assert await turns(rw_engine, tenant) == [
        ("user", "user", "ruko ruko ek minat", False),
        ("assistant", "llm", "ji.", False),
    ]


async def test_one_word_backchannel_during_bot_speech_does_not_interrupt(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan bataiye", "haan"], replies=[FakeTurn(LONG_REPLY)])
    media, call = await fake_call(deps, script)
    counts: list[int] = []

    async def caller() -> None:
        before = played(media)
        await say(media, "haan_bataiye")
        await until_playing(media, before)
        await media.send_silence(0.5)
        before_haan = cleared(media)
        await say(media, "haan")
        await until_quiet(media)
        counts.append(cleared(media) - before_haan)

    await converse(deps, media, short_opener(call), caller)
    assert counts == [0]
    assert media.serializer.barge_ins == 0
    assert len(script.requests) == 1
    assert ("assistant", "llm", LONG_REPLY, False) in await turns(rw_engine, tenant)


async def test_two_words_during_bot_speech_interrupt(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan bataiye", "ruko ruko ek minat"], replies=[FakeTurn(LONG_REPLY), FakeTurn("ji.")]
    )
    media, call = await fake_call(deps, script)

    async def caller() -> None:
        before = played(media)
        await say(media, "haan_bataiye")
        await until_playing(media, before)
        await media.send_silence(1.5)
        await say(media, "ruko_ruko")
        await until_quiet(media)

    await converse(deps, media, short_opener(call), caller)
    assert media.serializer.barge_ins == 1
    rows = await turns(rw_engine, tenant)
    [interrupted] = [row for row in rows if row[3]]
    assert interrupted[:2] == ("assistant", "llm")
    assert interrupted[2] and LONG_REPLY.startswith(interrupted[2]) and interrupted[2] != LONG_REPLY
    after = rows[rows.index(interrupted) + 1 :]
    assert after == [("user", "user", "ruko ruko ek minat", False), ("assistant", "llm", "ji.", False)]
    assert len(script.requests) == 2


async def test_turn_timing_events_and_new_latency_keys_reach_the_row(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan bataiye", "ruko ruko ek minat"],
        replies=[FakeTurn(LONG_REPLY), FakeTurn("ji.")],
        final_delay_s=0.2,
    )
    media, call = await fake_call(deps, script)

    async def caller() -> None:
        before = played(media)
        await say(media, "haan_bataiye")
        await until_playing(media, before)
        await media.send_silence(1.5)
        await say(media, "ruko_ruko")
        await until_quiet(media)

    await converse(deps, media, short_opener(call), caller)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        latency = (await conn.execute(select(Call.latency))).scalar_one()
        events = [(kind, payload) for kind, payload in await conn.execute(select(CallEvent.type, CallEvent.payload))]
    assert latency is not None
    timings = [payload for kind, payload in events if kind == "turn_timing"]
    assert [(timing["ended_by"], timing["fallback"]) for timing in timings] == [
        ("ExternalUserTurnStopStrategy", False)
    ] * 2
    assert all(200 <= timing["speech_end_to_final_ms"] < 400 for timing in timings)
    assert sorted(timing["latency_ms"] for timing in timings) == [latency["turn_p50"], latency["turn_p95"]]
    barge_ins = [payload for kind, payload in events if kind == "barge_in"]
    assert len(barge_ins) == cleared(media)
    assert [barge_in["counted"] for barge_in in barge_ins].count(True) == latency["interruptions"] == 1
    assert 200 <= latency["speech_end_to_final_p50"] <= latency["speech_end_to_final_p95"] < 400
    assert latency["stop_timeout_turns"] == 0
    assert latency["media_in_per_s_p5"] >= 45
    assert "media_rate_low" not in [kind for kind, _ in events]


async def test_speech_past_min_speech_s_during_bot_speech_interrupts(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan bataiye", "mujhe ek sawaal poochhna hai"], replies=[FakeTurn(LONG_REPLY), FakeTurn("ji.")]
    )
    media, call = await fake_call(deps, script)
    config = profile("pstn_c")
    config = config.model_copy(
        update={"barge_in": config.barge_in.model_copy(update={"min_words": 10, "min_speech_s": 0.2})}
    )
    waited: list[float] = []

    async def caller() -> None:
        before = played(media)
        await media.send_audio(clip("haan_bataiye"))
        after_clip = media.seq
        await until_playing(media, before)
        # Silero's answer to long_question depends on the silence that precedes it (its state decays) and on the
        # clip's phase against its 512-sample windows: send exactly 1.3 s after haan_bataiye whatever the reply took.
        assert media.seq <= after_clip + 65, "the reply took longer than 1.3 s"
        await media.send_silence(0.02 * (after_clip + 65 - media.seq))
        clear = asyncio.create_task(next_clear_audio(media, cleared(media)))
        began = time.monotonic()
        await say(media, "long_question")
        waited.append(await asyncio.wait_for(clear, 5) - began)
        await until_quiet(media)

    await converse(deps, media, with_profile(short_opener(call), config), caller)
    assert waited[0] >= config.vad.start_secs + config.barge_in.min_speech_s
    assert media.serializer.barge_ins == 1
    rows = await turns(rw_engine, tenant)
    [interrupted] = [row for row in rows if row[3]]
    assert interrupted[:2] == ("assistant", "llm")
    assert ("user", "user", "mujhe ek sawaal poochhna hai", False) in rows


async def test_one_word_while_the_bot_is_silent_starts_a_turn(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan bataiye", "haan"], replies=[FakeTurn("theek hai."), FakeTurn("ji.")])
    media, call = await fake_call(deps, script)

    async def caller() -> None:
        await say(media, "haan_bataiye")
        await until_quiet(media)
        await say(media, "haan")
        await until_quiet(media)

    await converse(deps, media, short_opener(call), caller)
    assert media.serializer.barge_ins == 0
    assert user_messages(script) == ["<call connected>", "haan bataiye", "haan"]
    assert await turns(rw_engine, tenant) == [
        ("user", "user", "haan bataiye", False),
        ("assistant", "llm", "theek hai.", False),
        ("user", "user", "haan", False),
        ("assistant", "llm", "ji.", False),
    ]


async def test_caller_talking_over_the_disclosure_is_transcribed_and_the_disclosure_plays_to_the_end(
    rw_engine, deps, tenant
):
    script = FakeScript(transcripts=["ruko ruko ek minat"], replies=[FakeTurn("ji.")])
    media, call = await fake_call(deps, script)
    call = await cached_disclosure(deps, tenant, call, 2.0)
    disclosure = call.compiled.fixed_texts["hi-IN"]["disclosure"].text
    overlap: list[float] = []

    async def caller() -> None:
        overlap.append(played_s(media))
        await say(media, "ruko_ruko")
        await until_quiet(media)

    await converse(deps, media, call, caller)
    assert 0 < overlap[0] < 2.0
    assert TONE * 1000 in played_audio(media)
    assert await turns(rw_engine, tenant) == [
        ("assistant", "system", disclosure, False),
        ("user", "user", "ruko ruko ek minat", False),
        ("assistant", "llm", "ji.", False),
    ]
    assert user_messages(script) == ["<call connected>", "ruko ruko ek minat"]


async def test_end_call_after_the_goals_ends_the_conversation(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan bataiye", "theek hai"],
        replies=[FakeTurn("aapka kaam ho gaya."), FakeTurn(tool=("end_call", {"reason": "goals_met"}))],
    )
    media, call = await fake_call(deps, script)
    farewell = call.compiled.fixed_texts["hi-IN"]["farewell"].text

    async def caller() -> None:
        await say(media, "haan_bataiye")
        await until_quiet(media)
        await say(media, "theek_hai")
        async with asyncio.timeout(10):
            while not media.closed.is_set():
                await media.send_silence(0.2)

    await converse(deps, media, short_opener(call), caller)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert (await conn.scalar(select(Call.ended_reason))) == "goals_met"
    assert await turns(rw_engine, tenant) == [
        ("user", "user", "haan bataiye", False),
        ("assistant", "llm", "aapka kaam ho gaya.", False),
        ("user", "user", "theek hai", False),
        ("assistant", "system", farewell, False),
    ]
