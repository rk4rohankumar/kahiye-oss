import asyncio
import base64
from dataclasses import replace
from pathlib import Path
from typing import Any

import audioop
import pytest
import respx
from engine_harness import CALL_UUID, SeededTenant, engine_deps, engine_settings, fake_call, seed_inbound_tenant
from factories import PLIVO_AUTH_ID, ensure_bucket, heartbeat
from pipecat_strict import PIPECAT_STRICT
from sqlalchemy import select
from structlog.testing import capture_logs

from kahiye.audio.speech import FAKE_PERIOD
from kahiye.contracts import FixedTextKey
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
RECORDINGS = "kahiye-test-degraded-recordings"
APOLOGY_TONE = audioop.lin2ulaw(FAKE_PERIOD, 2)
CLOSING_TONE = audioop.lin2ulaw(audioop.mul(FAKE_PERIOD, 2, 4), 2)
DISCLOSURE_TONE = audioop.lin2ulaw(audioop.mul(FAKE_PERIOD, 2, 3), 2)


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


def short_opener(call: ClaimedCall) -> ClaimedCall:
    texts = call.compiled.fixed_texts["hi-IN"]
    short = {
        key: text.model_copy(update={"text": "ab"}) if key in ("disclosure", "greeting") else text
        for key, text in texts.items()
    }
    return replace(call, compiled=call.compiled.model_copy(update={"fixed_texts": {"hi-IN": short}}))


async def cached_degraded_audio(deps, tenant: SeededTenant, call: ClaimedCall) -> tuple[ClaimedCall, bytes, bytes]:
    texts = dict(short_opener(call).compiled.fixed_texts["hi-IN"])
    clips: dict[FixedTextKey, bytes] = {"apology": APOLOGY_TONE * 1000, "closing": CLOSING_TONE * 500}
    for name, audio in clips.items():
        key = audio_cache_key(tenant.tenant_id, tenant.persona_version_id, f"{name}-degraded")
        await asyncio.to_thread(deps.storage.put, "audio_cache", key, audio, content_type="audio/basic")
        texts[name] = texts[name].model_copy(update={"audio_key": key})
    call = replace(call, compiled=call.compiled.model_copy(update={"fixed_texts": {"hi-IN": texts}}))
    return call, clips["apology"], clips["closing"]


def played_audio(media: FakeMedia) -> bytes:
    return b"".join(base64.b64decode(event["media"]["payload"]) for event in media.events("playAudio"))


def tones(media: FakeMedia) -> bytes:
    return played_audio(media).replace(b"\xff", b"")


async def until_closed(media: FakeMedia) -> None:
    async with asyncio.timeout(15):
        while not media.closed.is_set():
            await media.send_silence(0.2)


async def converse(deps, media: FakeMedia, call: ClaimedCall, caller) -> None:
    async def caller_then_hang_up() -> None:
        await media.send_silence(0.6)
        await caller()
        await media.disconnect()

    async with asyncio.timeout(40):
        await asyncio.gather(run_call(deps, media, call), caller_then_hang_up())
    await asyncio.gather(*deps.background)


async def ended(engine, tenant: SeededTenant) -> tuple[Any, list[tuple[str, dict[str, Any]]], list[tuple[Any, ...]]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        reason = await conn.scalar(select(Call.ended_reason))
        events = [(kind, payload) for kind, payload in await conn.execute(select(CallEvent.type, CallEvent.payload))]
        query = select(CallTurn.role, CallTurn.source, CallTurn.spoken_text, CallTurn.interrupted)
        rows = [tuple(row) for row in await conn.execute(query.order_by(CallTurn.seq))]
    return reason, events, [row for row in rows if row[2] != "ab"]


def provider_errors(events: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    return [payload for kind, payload in events if kind == "error"]


async def test_stt_failure_plays_apology_and_closing_then_ends_provider_error(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript(stt_fail_at_s=1.0))
    call, apology, closing = await cached_degraded_audio(deps, tenant, call)
    texts = call.compiled.fixed_texts["hi-IN"]
    await converse(deps, media, call, lambda: until_closed(media))
    reason, events, rows = await ended(rw_engine, tenant)
    assert tones(media).endswith(apology + closing)
    assert reason == "provider_error"
    [error] = provider_errors(events)
    assert error["kind"] == "provider" and error["message"].startswith("FakeSTT#")
    assert rows == [
        ("assistant", "system", texts["apology"].text, False),
        ("assistant", "system", texts["closing"].text, False),
    ]


async def test_the_apology_waits_behind_audio_already_queued(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript(stt_fail_at_s=1.0))
    call, apology, closing = await cached_degraded_audio(deps, tenant, call)
    texts = dict(call.compiled.fixed_texts["hi-IN"])
    key = audio_cache_key(tenant.tenant_id, tenant.persona_version_id, "disclosure-long")
    disclosure = DISCLOSURE_TONE * 3000
    await asyncio.to_thread(deps.storage.put, "audio_cache", key, disclosure, content_type="audio/basic")
    texts["disclosure"] = texts["disclosure"].model_copy(update={"audio_key": key})
    call = replace(call, compiled=call.compiled.model_copy(update={"fixed_texts": {"hi-IN": texts}}))
    await converse(deps, media, call, lambda: until_closed(media))
    reason, events, _ = await ended(rw_engine, tenant)
    assert reason == "provider_error" and len(provider_errors(events)) == 1
    played = tones(media)
    assert played.startswith(disclosure) and played.endswith(apology + closing)


async def test_an_stt_failure_mid_answer_cuts_the_answer_for_the_apology(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji " * 150)], stt_fail_at_s=4.0)
    media, call = await fake_call(deps, script)
    call, apology, closing = await cached_degraded_audio(deps, tenant, call)

    async def caller() -> None:
        await media.send_audio((CLIPS / "haan_bataiye.ulaw").read_bytes())
        await until_closed(media)

    await converse(deps, media, call, caller)
    reason, events, rows = await ended(rw_engine, tenant)
    assert reason == "provider_error" and len(provider_errors(events)) == 1
    assert tones(media).endswith(apology + closing)
    [answer] = [row for row in rows if row[1] == "llm"]
    assert answer[3] is True
    assert media.serializer.barge_ins == 0
    assert not any(payload["counted"] for kind, payload in events if kind == "barge_in")


async def test_an_answer_that_arrives_after_the_stt_failure_is_never_spoken(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji " * 150, delay_s=4.0)], stt_fail_at_s=4.0)
    media, call = await fake_call(deps, script)
    call, apology, closing = await cached_degraded_audio(deps, tenant, call)

    async def caller() -> None:
        await media.send_audio((CLIPS / "haan_bataiye.ulaw").read_bytes())
        await until_closed(media)

    await converse(deps, media, call, caller)
    reason, _, rows = await ended(rw_engine, tenant)
    assert reason == "provider_error"
    assert tones(media).endswith(apology + closing)
    assert [row for row in rows if row[1] == "llm"] == []


async def test_tts_failure_still_plays_the_cached_apology(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript(tts_fail_at_s=1.0))
    call, apology, closing = await cached_degraded_audio(deps, tenant, call)
    await converse(deps, media, call, lambda: until_closed(media))
    reason, events, _ = await ended(rw_engine, tenant)
    assert tones(media).endswith(apology + closing)
    assert reason == "provider_error"
    [error] = provider_errors(events)
    assert error["message"].startswith("FakeTTS#")


async def test_missing_apology_audio_falls_back_to_tts_when_tts_is_alive(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript(stt_fail_at_s=1.0))
    call = short_opener(call)
    texts = call.compiled.fixed_texts["hi-IN"]
    assert texts["apology"].audio_key is None and texts["closing"].audio_key is None
    await converse(deps, media, call, lambda: until_closed(media))
    reason, _, rows = await ended(rw_engine, tenant)
    assert reason == "provider_error"
    spoken = " ".join(row[2] for row in rows if row[:2] == ("assistant", "system"))
    assert spoken == f"{texts['apology'].text} {texts['closing'].text}"


async def test_missing_audio_with_tts_down_ends_without_audio(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript(tts_fail_at_s=1.0))
    played: list[bytes] = []

    async def caller() -> None:
        await media.send_silence(0.3)
        played.append(played_audio(media))
        await until_closed(media)

    with capture_logs() as logs:
        await converse(deps, media, short_opener(call), caller)
    reason, events, rows = await ended(rw_engine, tenant)
    assert reason == "provider_error" and len(provider_errors(events)) == 1
    assert played_audio(media) == played[0]
    assert rows == []
    missing = [log["key"] for log in logs if log["event"] == "line_audio_missing"]
    assert missing == ["apology", "closing"]
    assert all(log["log_level"] == "error" for log in logs if log["event"] == "line_audio_missing")


async def test_a_barge_in_cannot_cut_the_apology(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["ruko ruko ek minat"], tts_fail_at_s=1.0)
    media, call = await fake_call(deps, script)
    call, apology, closing = await cached_degraded_audio(deps, tenant, call)

    async def caller() -> None:
        await media.send_silence(0.8)
        await media.send_audio((CLIPS / "ruko_ruko.ulaw").read_bytes())
        await until_closed(media)

    await converse(deps, media, call, caller)
    reason, _, rows = await ended(rw_engine, tenant)
    assert reason == "provider_error"
    sent = [message for message in media.sent if message["event"] in ("playAudio", "clearAudio")]
    last_clear = max((i for i, message in enumerate(sent) if message["event"] == "clearAudio"), default=-1)
    after = b"".join(
        base64.b64decode(m["media"]["payload"]) for m in sent[last_clear + 1 :] if m["event"] == "playAudio"
    )
    assert apology + closing in after.replace(b"\xff", b"")
    assert media.serializer.barge_ins == 0
    assert script.requests == []
    assert [row for row in rows if row[3]] == []


async def test_tool_call_as_text_is_never_spoken(rw_engine, deps, tenant):
    markup = '<function_calls><invoke name="end_call"/></function_calls>'
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn(f"{markup} ji.")])
    media, call = await fake_call(deps, script)

    async def caller() -> None:
        await media.send_audio((CLIPS / "haan_bataiye.ulaw").read_bytes())
        async with asyncio.timeout(15):
            while not any(row[1] == "llm" for row in (await ended(rw_engine, tenant))[2]):
                await media.send_silence(0.5)
        await media.send_silence(1.0)

    await converse(deps, media, short_opener(call), caller)
    reason, events, rows = await ended(rw_engine, tenant)
    assert reason == "callee_hangup"
    assert rows == [("user", "user", "haan bataiye", False), ("assistant", "llm", "ji.", False)]
    assert [payload for kind, payload in events if kind == "tool_text_suppressed"] == [
        {"model": "claude-haiku-4-5", "text": markup}
    ]
