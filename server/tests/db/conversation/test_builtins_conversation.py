import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import respx
from compile_fixtures import compile_inputs, flow_agent
from engine_harness import (
    CALL_UUID,
    KEY,
    SeededTenant,
    engine_deps,
    engine_settings,
    fake_call,
    seed_inbound_tenant,
)
from factories import PLIVO_AUTH_ID, ensure_bucket, heartbeat
from pipecat_strict import PIPECAT_STRICT
from pydantic import SecretStr
from sqlalchemy import select

from kahiye.compiler import compile_call
from kahiye.contracts import CompiledCall
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call, CallEvent, CallTurn
from kahiye.core.models.telephony import DncEntry
from kahiye.core.phone import phone_hmac
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.engine.media import FakeMedia
from kahiye.engine.session import run_call
from kahiye.engine.socket import ClaimedCall
from kahiye.telephony.plivo.applications import PLIVO_API_BASE

pytestmark = PIPECAT_STRICT
KMS = LocalKms(bytes(range(32)))
CLIPS = Path(__file__).parents[2] / "fixtures" / "audio"


@pytest.fixture
async def deps(pg, minio):
    settings = engine_settings(pg, minio, bucket_recordings="kahiye-test-builtins-recordings")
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
    with respx.mock(base_url=PLIVO_API_BASE, assert_all_called=False) as plivo:
        plivo.delete(f"/v1/Account/{PLIVO_AUTH_ID}/Call/{CALL_UUID}/").respond(204)
        yield plivo


def short_opener(call: ClaimedCall, plan: CompiledCall | None = None, **limits: int) -> ClaimedCall:
    plan = (plan or call.compiled).model_copy(update={"call": call.compiled.call})
    texts = {
        locale: {
            key: text.model_copy(update={"text": "ab"}) if key in ("disclosure", "greeting") else text
            for key, text in fixed.items()
        }
        for locale, fixed in plan.fixed_texts.items()
    }
    policies = plan.policies.model_copy(update={"limits": plan.policies.limits.model_copy(update=limits)})
    compiled: CompiledCall = plan.model_copy(update={"fixed_texts": texts, "policies": policies})
    return replace(call, compiled=compiled)


async def speak(media: FakeMedia, name: str) -> None:
    await media.send_silence(0.3)
    await media.send_audio((CLIPS / f"{name}.ulaw").read_bytes())


async def speak_after(media: FakeMedia, script: FakeScript, requests: int, name: str) -> None:
    async with asyncio.timeout(15):
        while len(script.requests) < requests:
            await media.send_silence(0.2)
    await media.send_silence(2.5)
    await speak(media, name)


async def converse(deps, media: FakeMedia, call: ClaimedCall, caller) -> None:
    async def until_closed() -> None:
        await caller()
        async with asyncio.timeout(20):
            while not media.closed.is_set():
                await media.send_silence(0.2)

    async with asyncio.timeout(60):
        await asyncio.gather(run_call(deps, media, call), until_closed())


async def ended(engine, tenant: SeededTenant) -> tuple[Any, list[tuple[str, dict[str, Any]]], list[str]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        reason = await conn.scalar(select(Call.ended_reason))
        query = select(CallEvent.type, CallEvent.payload).order_by(CallEvent.seq)
        events = [(kind, payload) for kind, payload in await conn.execute(query)]
        turns = select(CallTurn.spoken_text).where(CallTurn.role == "assistant").order_by(CallTurn.seq)
        spoken = list((await conn.scalars(turns)).all())
    return reason, events, spoken


def of(events: list[tuple[str, dict[str, Any]]], kind: str) -> list[dict[str, Any]]:
    return [payload for name, payload in events if name == kind]


async def test_silence_probes_then_the_farewell_end_the_call_as_silence(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji, boliye.")])
    media, call = await fake_call(deps, script)
    await converse(
        deps, media, short_opener(call, silence_probe_s=1, max_probes=2), lambda: speak(media, "haan_bataiye")
    )
    reason, events, spoken = await ended(rw_engine, tenant)
    texts = call.compiled.fixed_texts["hi-IN"]
    assert reason == "silence"
    assert of(events, "silence_probe") == [{"n": 1}, {"n": 2}]
    assert spoken[-3:] == [texts["silence_probe"].text, texts["silence_probe"].text, texts["farewell"].text]


async def dnc_rows(engine, tenant: SeededTenant) -> list[tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        query = select(DncEntry.phone_hmac, DncEntry.source, DncEntry.call_id)
        return [tuple(row) for row in await conn.execute(query)]


async def test_opt_out_tool_writes_dnc_then_confirms_and_ends(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["mujhe aage se calls nahi chahiye"], replies=[FakeTurn(tool=("opt_out", {}))])
    media, call = await fake_call(deps, script)
    await converse(deps, media, short_opener(call), lambda: speak(media, "haan_bataiye"))
    reason, events, spoken = await ended(rw_engine, tenant)
    assert reason == "opt_out" and of(events, "opt_out") == [{"source": "tool"}]
    assert spoken[-1] == call.compiled.fixed_texts["hi-IN"]["opt_out_confirmation"].text
    assert await dnc_rows(rw_engine, tenant) == [
        (phone_hmac(SecretStr(KEY), "+919000000002"), "in_call_tool", call.call_id)
    ]


async def test_decline_recording_discards_the_buffer_and_the_call_continues(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["isse save mat kijiye", "haan bataiye", "theek hai"],
        replies=[
            FakeTurn(tool=("decline_recording", {})),
            FakeTurn("ji, bataiye."),
            FakeTurn(tool=("end_call", {"reason": "goals_met"})),
        ],
    )
    media, call = await fake_call(deps, script)
    assert call.compiled.policies.recording is True

    async def caller() -> None:
        await speak(media, "haan_bataiye")
        await speak_after(media, script, 1, "haan_bataiye")
        await speak_after(media, script, 2, "theek_hai")

    await converse(deps, media, short_opener(call), caller)
    await asyncio.gather(*deps.background)
    reason, events, spoken = await ended(rw_engine, tenant)
    texts = call.compiled.fixed_texts["hi-IN"]
    assert reason == "goals_met" and of(events, "recording_declined") == [{"source": "tool"}]
    assert texts["recording_stopped"].text in spoken and "ji, bataiye." in spoken
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert (await conn.execute(select(Call.recording_status, Call.recording_key))).one() == ("declined", None)
    listing = deps.storage.client.list_objects_v2(Bucket=deps.settings.bucket_recordings, Prefix=str(tenant.tenant_id))
    assert listing["KeyCount"] == 0


async def test_in_call_fields_reach_calls_fields_at_finalise(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["billing ke baare mein"],
        replies=[
            FakeTurn(tool=("save_answers", {"reason": "billing"})),
            FakeTurn(tool=("end_call", {"reason": "goals_met"})),
        ],
    )
    media, call = await fake_call(deps, script)
    plan = compile_call(compile_inputs(agent=flow_agent()))
    await converse(deps, media, short_opener(call, plan), lambda: speak(media, "haan_bataiye"))
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert (await conn.execute(select(Call.ended_reason, Call.fields))).one() == (
            "goals_met",
            {"reason": "billing"},
        )
