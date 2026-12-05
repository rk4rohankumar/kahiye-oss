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
from sqlalchemy import select, update

from kahiye.audio.speech import FAKE_PERIOD
from kahiye.contracts import FixedTextKey
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call, CallEvent, CallTurn
from kahiye.core.models.telephony import PhoneNumber
from kahiye.core.storage import audio_cache_key
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.engine.media import FakeMedia
from kahiye.engine.session import run_call
from kahiye.engine.socket import ClaimedCall
from kahiye.telephony.plivo.applications import PLIVO_API_BASE

pytestmark = PIPECAT_STRICT
KMS = LocalKms(bytes(range(32)))
CLIPS = Path(__file__).parents[2] / "fixtures" / "audio"
RECORDINGS = "kahiye-test-fault-hooks-recordings"
FILLER_TONE = audioop.lin2ulaw(audioop.mul(FAKE_PERIOD, 2, 2), 2)
APOLOGY_TONE = audioop.lin2ulaw(FAKE_PERIOD, 2)
CLOSING_TONE = audioop.lin2ulaw(audioop.mul(FAKE_PERIOD, 2, 4), 2)
CLIPS_BY_NAME: dict[FixedTextKey, bytes] = {
    "ttft_filler": FILLER_TONE * 500,
    "apology": APOLOGY_TONE * 500,
    "closing": CLOSING_TONE * 500,
}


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


async def faulted_call(
    deps, rw_engine, tenant: SeededTenant, script: FakeScript, faults: dict[str, Any]
) -> tuple[FakeMedia, ClaimedCall]:
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        number = PhoneNumber.id == tenant.phone_number_id
        await conn.execute(update(PhoneNumber).where(number).values(test_faults=faults))
    media, call = await fake_call(deps, script)
    texts = dict(call.compiled.fixed_texts["hi-IN"])
    for key in ("disclosure", "greeting"):
        texts[key] = texts[key].model_copy(update={"text": "ab"})
    for name, audio in CLIPS_BY_NAME.items():
        key = audio_cache_key(tenant.tenant_id, tenant.persona_version_id, f"{name}-fault-hooks")
        await asyncio.to_thread(deps.storage.put, "audio_cache", key, audio, content_type="audio/basic")
        texts[name] = texts[name].model_copy(update={"audio_key": key})
    limits = call.compiled.policies.limits.model_copy(update={"silence_probe_s": 600})
    policies = call.compiled.policies.model_copy(update={"limits": limits})
    compiled = call.compiled.model_copy(update={"fixed_texts": {"hi-IN": texts}, "policies": policies})
    return media, replace(call, compiled=compiled)


def tones(media: FakeMedia) -> bytes:
    return b"".join(base64.b64decode(e["media"]["payload"]) for e in media.events("playAudio")).replace(b"\xff", b"")


async def until_quiet(media: FakeMedia) -> None:
    count = -1
    async with asyncio.timeout(20):
        while count != len(media.events("playAudio")):
            count = len(media.events("playAudio"))
            await media.send_silence(5.0)


async def converse(deps, media: FakeMedia, call: ClaimedCall, clips: list[str]) -> None:
    async def caller() -> None:
        await media.send_silence(0.6)
        for name in clips:
            await media.send_audio((CLIPS / f"{name}.ulaw").read_bytes())
            await until_quiet(media)
        async with asyncio.timeout(20):
            while not clips and not media.closed.is_set():
                await media.send_silence(0.2)
        await media.disconnect()

    async with asyncio.timeout(60):
        await asyncio.gather(run_call(deps, media, call), caller())
    await asyncio.gather(*deps.background)


async def ended(rw_engine, tenant: SeededTenant) -> tuple[Any, list[tuple[str, dict[str, Any]]], list[tuple[Any, ...]]]:
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        row = (await conn.execute(select(Call.ended_reason, Call.latency))).one()
        events = [(kind, payload) for kind, payload in await conn.execute(select(CallEvent.type, CallEvent.payload))]
        query = select(CallTurn.role, CallTurn.source, CallTurn.spoken_text)
        rows = [tuple(turn) for turn in await conn.execute(query.order_by(CallTurn.seq)) if turn.spoken_text != "ab"]
    return row, events, rows


def of(events: list[tuple[str, dict[str, Any]]], kind: str) -> list[dict[str, Any]]:
    return [payload for name, payload in events if name == kind]


async def test_stt_fail_after_s_plays_the_apology_and_ends_provider_error(rw_engine, deps, tenant):
    media, call = await faulted_call(deps, rw_engine, tenant, FakeScript(), {"stt_fail_after_s": 1.5})
    assert call.compiled.policies.faults is not None and call.compiled.policies.faults.stt_fail_after_s == 1.5
    await converse(deps, media, call, [])
    row, events, rows = await ended(rw_engine, tenant)
    assert row.ended_reason == "provider_error"
    [injected] = of(events, "fault_injected")
    assert injected["field"] == "stt_fail_after_s" and 1500 <= injected["at_ms"] < 2500
    [error] = of(events, "error")
    assert error["kind"] == "provider" and error["message"].startswith("FakeSTT#")
    assert tones(media).endswith(CLIPS_BY_NAME["apology"] + CLIPS_BY_NAME["closing"])
    texts = call.compiled.fixed_texts["hi-IN"]
    assert rows == [("assistant", "system", texts["apology"].text), ("assistant", "system", texts["closing"].text)]


async def test_llm_ttft_delay_s_plays_the_filler_and_the_fallback_answers(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("pehle wala jawab.")])
    media, call = await faulted_call(deps, rw_engine, tenant, script, {"llm_ttft_delay_s": 6})
    await converse(deps, media, call, ["haan_bataiye"])
    row, events, rows = await ended(rw_engine, tenant)
    assert row.ended_reason == "callee_hangup"
    [fallback] = of(events, "ttft_fallback")
    assert (fallback["cause"], fallback["primary"], fallback["fallback"]) == (
        "slow",
        "claude-haiku-4-5",
        "claude-sonnet-5",
    )
    assert [request.abandoned for request in script.requests] == [True]
    assert len(script.fallback_requests) == 1
    assert CLIPS_BY_NAME["ttft_filler"] in tones(media)
    filler = call.compiled.fixed_texts["hi-IN"]["ttft_filler"].text
    assert rows == [
        ("user", "user", "haan bataiye"),
        ("assistant", "system", filler),
        ("assistant", "llm", "ji, bataiye."),
    ]
    assert row.latency["ttft_fallbacks"] == 1


async def test_end_call_from_the_fallback_ends_a_slow_primary_call(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan bataiye"],
        replies=[FakeTurn("pehle wala jawab.")],
        fallback_replies=[FakeTurn("theek hai, dhanyavaad.", tool=("end_call", {"reason": "goals_met"}))],
    )
    media, call = await faulted_call(deps, rw_engine, tenant, script, {"llm_ttft_delay_s": 6})

    async def caller() -> None:
        await media.send_silence(0.6)
        await media.send_audio((CLIPS / "haan_bataiye.ulaw").read_bytes())
        async with asyncio.timeout(25):
            while not media.closed.is_set():
                await media.send_silence(0.2)

    async with asyncio.timeout(60):
        await asyncio.gather(run_call(deps, media, call), caller())
    await asyncio.gather(*deps.background)
    row, events, _ = await ended(rw_engine, tenant)
    assert row.ended_reason == "goals_met"
    assert [payload["name"] for kind, payload in events if kind == "tool_call"] == ["end_call"]


async def test_end_call_after_several_fallback_turns_ends_the_call(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan bataiye", "ji", "theek hai"],
        replies=[FakeTurn("pehla."), FakeTurn("doosra."), FakeTurn("teesra.")],
        fallback_replies=[
            FakeTurn("ek."),
            FakeTurn("do."),
            FakeTurn("theek hai, dhanyavaad.", tool=("end_call", {"reason": "goals_met"})),
        ],
    )
    media, call = await faulted_call(deps, rw_engine, tenant, script, {"llm_ttft_delay_s": 6})

    async def caller() -> None:
        await media.send_silence(0.6)
        for name in ("haan_bataiye", "ji", "theek_hai"):
            await media.send_audio((CLIPS / f"{name}.ulaw").read_bytes())
            await until_quiet(media)
        async with asyncio.timeout(25):
            while not media.closed.is_set():
                await media.send_silence(0.2)

    async with asyncio.timeout(120):
        await asyncio.gather(run_call(deps, media, call), caller())
    await asyncio.gather(*deps.background)
    row, events, _ = await ended(rw_engine, tenant)
    assert row.ended_reason == "goals_met"
