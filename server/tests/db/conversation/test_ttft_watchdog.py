import asyncio
import base64
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import audioop
import pytest
import respx
from engine_harness import CALL_UUID, SeededTenant, engine_deps, engine_settings, fake_call, seed_inbound_tenant
from factories import PLIVO_AUTH_ID, ensure_bucket, heartbeat
from pipecat_strict import PIPECAT_STRICT
from sqlalchemy import select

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
RECORDINGS = "kahiye-test-watchdog-recordings"
FILLER_TONE = audioop.lin2ulaw(audioop.mul(FAKE_PERIOD, 2, 2), 2)
APOLOGY_TONE = audioop.lin2ulaw(FAKE_PERIOD, 2)
CLOSING_TONE = audioop.lin2ulaw(audioop.mul(FAKE_PERIOD, 2, 4), 2)
SLOW = FakeTurn("pehle wala jawab.", delay_s=10)


@dataclass
class Outcome:
    reason: str | None
    latency: dict[str, Any]
    events: list[tuple[str, dict[str, Any]]]
    rows: list[tuple[Any, ...]]
    media: FakeMedia
    call: ClaimedCall
    filler_after_request_s: float | None = None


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


async def with_cached_texts(deps, tenant: SeededTenant, call: ClaimedCall, idle_timeout_s: int | None) -> ClaimedCall:
    texts = dict(call.compiled.fixed_texts["hi-IN"])
    for key in ("disclosure", "greeting"):
        texts[key] = texts[key].model_copy(update={"text": "ab"})
    clips: dict[FixedTextKey, bytes] = {
        "ttft_filler": FILLER_TONE * 500,
        "apology": APOLOGY_TONE * 500,
        "closing": CLOSING_TONE * 500,
    }
    for name, audio in clips.items():
        key = audio_cache_key(tenant.tenant_id, tenant.persona_version_id, f"{name}-watchdog")
        await asyncio.to_thread(deps.storage.put, "audio_cache", key, audio, content_type="audio/basic")
        texts[name] = texts[name].model_copy(update={"audio_key": key})
    limits = call.compiled.policies.limits.model_copy(update={"silence_probe_s": 600})
    policies = call.compiled.policies.model_copy(update={"limits": limits})
    compiled = call.compiled.model_copy(update={"fixed_texts": {"hi-IN": texts}, "policies": policies})
    if idle_timeout_s is not None:
        config = compiled.turn_profile.config
        silence = config.silence.model_copy(update={"idle_timeout_s": idle_timeout_s})
        profile = compiled.turn_profile.model_copy(update={"config": config.model_copy(update={"silence": silence})})
        compiled = compiled.model_copy(update={"turn_profile": profile})
    return replace(call, compiled=compiled)


def tones_of(messages: list[dict[str, Any]]) -> bytes:
    played = b"".join(base64.b64decode(m["media"]["payload"]) for m in messages if m.get("event") == "playAudio")
    return played.replace(b"\xff", b"")


def tones(media: FakeMedia) -> bytes:
    return tones_of(media.sent)


async def until_quiet(media: FakeMedia, quiet_s: float = 5.0) -> None:
    count = -1
    async with asyncio.timeout(20):
        while count != len(media.events("playAudio")):
            count = len(media.events("playAudio"))
            await media.send_silence(quiet_s)


async def run(
    deps,
    rw_engine,
    tenant: SeededTenant,
    script: FakeScript,
    clips: list[str],
    *,
    idle_timeout_s: int | None = None,
    until_closed: bool = False,
) -> Outcome:
    media, call = await fake_call(deps, script)
    call = await with_cached_texts(deps, tenant, call, idle_timeout_s)
    filler_seen: list[float] = []

    async def watch() -> None:
        for _ in range(3000):
            if FILLER_TONE * 10 in tones(media):
                filler_seen.append(time.monotonic())
                return
            await asyncio.sleep(0.02)

    async def caller() -> None:
        watcher = asyncio.create_task(watch())
        await media.send_silence(0.6)
        for name in clips:
            await media.send_audio((CLIPS / f"{name}.ulaw").read_bytes())
            await until_quiet(media)
        async with asyncio.timeout(20):
            while until_closed and not media.closed.is_set():
                await media.send_silence(0.2)
        watcher.cancel()
        await media.disconnect()

    async with asyncio.timeout(60):
        await asyncio.gather(run_call(deps, media, call), caller())
    await asyncio.gather(*deps.background)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        row = (await conn.execute(select(Call.ended_reason, Call.latency))).one()
        events = [(kind, payload) for kind, payload in await conn.execute(select(CallEvent.type, CallEvent.payload))]
        query = select(CallTurn.role, CallTurn.source, CallTurn.spoken_text, CallTurn.interrupted)
        rows = [tuple(turn) for turn in await conn.execute(query.order_by(CallTurn.seq)) if turn.spoken_text != "ab"]
    filler_after = filler_seen[0] - script.requests[0].at if filler_seen else None
    return Outcome(row.ended_reason, row.latency, events, rows, media, call, filler_after)


def of(events: list[tuple[str, dict[str, Any]]], kind: str) -> list[dict[str, Any]]:
    return [payload for name, payload in events if name == kind]


def slow_primary() -> FakeScript:
    return FakeScript(transcripts=["haan bataiye"], replies=[SLOW])


async def test_slow_primary_plays_the_filler_at_3_5_s_and_the_fallback_answers_the_same_context(
    rw_engine, deps, tenant
):
    script = slow_primary()
    outcome = await run(deps, rw_engine, tenant, script, ["haan_bataiye"])
    assert outcome.filler_after_request_s is not None and 3.2 <= outcome.filler_after_request_s <= 3.8
    [primary], [fallback] = script.requests, script.fallback_requests
    assert fallback.messages == primary.messages
    assert primary.abandoned and not fallback.abandoned
    [event] = of(outcome.events, "ttft_fallback")
    assert (event["cause"], event["primary"], event["fallback"]) == ("slow", "claude-haiku-4-5", "claude-sonnet-5")
    assert 3400 <= event["waited_ms"] <= 3800 and 0 <= event["fallback_ttft_ms"] < 1000
    assert of(outcome.events, "provider_failover") == []
    assert FILLER_TONE * 500 in tones(outcome.media)


async def test_the_watchdog_never_sends_clear_audio_for_the_filler(rw_engine, deps, tenant):
    outcome = await run(deps, rw_engine, tenant, slow_primary(), ["haan_bataiye"])
    assert of(outcome.events, "ttft_fallback")
    sent = outcome.media.sent
    filler = FILLER_TONE * 10
    first_filler = next(i for i, message in enumerate(sent) if filler in tones_of([message]))
    assert [message for message in sent[first_filler:] if message.get("event") == "clearAudio"] == []
    assert outcome.media.serializer.barge_ins == 0


async def test_filler_and_reply_are_two_turn_rows(rw_engine, deps, tenant):
    outcome = await run(deps, rw_engine, tenant, slow_primary(), ["haan_bataiye"])
    filler = outcome.call.compiled.fixed_texts["hi-IN"]["ttft_filler"].text
    assert outcome.rows == [
        ("user", "user", "haan bataiye", False),
        ("assistant", "system", filler, False),
        ("assistant", "llm", "ji, bataiye.", False),
    ]


async def test_the_cancelled_primary_produces_no_late_tokens_tts_input_or_context_entry(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan bataiye", "haan"],
        replies=[FakeTurn("pehle wala jawab.", delay_s=4.0), FakeTurn("theek hai.")],
    )
    outcome = await run(deps, rw_engine, tenant, script, ["haan_bataiye", "haan"])
    assert [request.abandoned for request in script.requests] == [True, False]
    assert all("pehle wala" not in row[2] for row in outcome.rows)
    later = [message["content"] for message in script.requests[1].messages if message["role"] == "assistant"]
    assert any("ji, bataiye." in str(content) for content in later)
    assert all("pehle wala" not in str(content) for content in later)


async def test_the_primary_is_restored_for_the_next_turn(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan bataiye", "haan"], replies=[SLOW, FakeTurn("theek hai.")])
    outcome = await run(deps, rw_engine, tenant, script, ["haan_bataiye", "haan"])
    assert (len(script.requests), len(script.fallback_requests)) == (2, 1)
    assert outcome.rows[-1] == ("assistant", "llm", "theek hai.", False)


async def test_a_transient_primary_error_falls_back(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan bataiye", "haan"],
        replies=[FakeTurn(error="fake overloaded_error"), FakeTurn("theek hai.")],
    )
    outcome = await run(deps, rw_engine, tenant, script, ["haan_bataiye", "haan"])
    [event] = of(outcome.events, "ttft_fallback")
    assert event["cause"] == "error" and event["waited_ms"] < 1000
    assert of(outcome.events, "provider_failover") == [] and of(outcome.events, "error") == []
    assert (len(script.requests), len(script.fallback_requests)) == (2, 1)
    assert [row[2] for row in outcome.rows if row[1] == "llm"] == ["ji, bataiye.", "theek hai."]


async def test_completion_timeout_before_the_first_token_falls_back(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn(timeout=True)])
    outcome = await run(deps, rw_engine, tenant, script, ["haan_bataiye"])
    [event] = of(outcome.events, "ttft_fallback")
    assert event["cause"] == "timeout"
    assert ("assistant", "llm", "ji, bataiye.", False) in outcome.rows


async def test_second_failure_on_the_fallback_degrades(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan bataiye"], replies=[SLOW], fallback_replies=[SLOW])
    outcome = await run(deps, rw_engine, tenant, script, ["haan_bataiye"], until_closed=True)
    assert outcome.reason == "provider_error"
    [event] = of(outcome.events, "ttft_fallback")
    assert (event["cause"], event["fallback_ttft_ms"]) == ("slow", None)
    [error] = of(outcome.events, "error")
    assert error == {"kind": "provider", "message": "llm fallback gave no first token in 3.5 s"}
    assert tones(outcome.media).endswith(APOLOGY_TONE * 500 + CLOSING_TONE * 500)


async def test_mid_stream_error_degrades_without_a_second_answer(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("aadha jawab.", error="stream broke")])
    outcome = await run(deps, rw_engine, tenant, script, ["haan_bataiye"], until_closed=True)
    assert outcome.reason == "provider_error" and script.fallback_requests == []
    assert of(outcome.events, "ttft_fallback") == []
    assert of(outcome.events, "error") == [{"kind": "provider", "message": "stream broke"}]


async def test_a_permanent_primary_failure_stays_on_the_fallback(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan bataiye", "haan"],
        replies=[FakeTurn(fail=True), FakeTurn("primary again.")],
        fallback_replies=[FakeTurn("ji, bataiye."), FakeTurn("theek hai.")],
    )
    outcome = await run(deps, rw_engine, tenant, script, ["haan_bataiye", "haan"])
    assert (len(script.requests), len(script.fallback_requests)) == (1, 2)
    assert of(outcome.events, "provider_failover") == [{"from": "claude-haiku-4-5", "to": "claude-sonnet-5"}]
    assert [event["cause"] for event in of(outcome.events, "ttft_fallback")] == ["error"]
    assert [row[2] for row in outcome.rows if row[1] == "llm"] == ["ji, bataiye.", "theek hai."]
    assert (outcome.latency["ttft_fallbacks"], outcome.latency["failovers"]) == (1, 2)


async def test_no_silence_end_during_a_fallback_run(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan bataiye"], replies=[SLOW], fallback_replies=[FakeTurn("ji, bataiye.", delay_s=1.0)]
    )
    outcome = await run(deps, rw_engine, tenant, script, ["haan_bataiye"], idle_timeout_s=2, until_closed=True)
    assert outcome.reason == "silence"
    assert ("assistant", "llm", "ji, bataiye.", False) in outcome.rows


async def test_failovers_and_ttft_fallbacks_reach_latency(rw_engine, deps, tenant):
    outcome = await run(deps, rw_engine, tenant, slow_primary(), ["haan_bataiye"])
    assert (outcome.latency["ttft_fallbacks"], outcome.latency["failovers"]) == (1, 1)


async def test_a_first_token_during_the_filler_fetch_is_abandoned_too(rw_engine, deps, tenant, monkeypatch):
    real_get = deps.storage.get

    def slow_get(bucket: Any, key: str) -> bytes:
        if key.endswith("ttft_filler-watchdog.ulaw"):
            time.sleep(0.4)
        return real_get(bucket, key)

    monkeypatch.setattr(deps.storage, "get", slow_get)
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("pehle wala jawab.", delay_s=3.7)])
    outcome = await run(deps, rw_engine, tenant, script, ["haan_bataiye"])
    [primary], [fallback] = script.requests, script.fallback_requests
    assert primary.abandoned and not fallback.abandoned
    [event] = of(outcome.events, "ttft_fallback")
    assert event["cause"] == "slow" and 0 <= event["fallback_ttft_ms"] < 1000
    assert [row[2] for row in outcome.rows if row[1] == "llm"] == ["ji, bataiye."]
    assert FILLER_TONE * 500 in tones(outcome.media)
