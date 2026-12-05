import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import respx
from compile_fixtures import bilingual_persona, compile_inputs, flow_agent
from engine_harness import CALL_UUID, SeededTenant, engine_deps, engine_settings, fake_call, seed_inbound_tenant
from factories import PLIVO_AUTH_ID, ensure_bucket, heartbeat
from pipecat_strict import PIPECAT_STRICT
from publish import load
from sqlalchemy import select

from kahiye.compiler import compile_call
from kahiye.contracts import AgentConfig, CalleeContext, CompiledCall
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call, CallEvent, CallTurn
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.engine.media import FakeMedia
from kahiye.engine.session import run_call
from kahiye.engine.socket import ClaimedCall
from kahiye.telephony.plivo.applications import PLIVO_API_BASE

pytestmark = PIPECAT_STRICT
KMS = LocalKms(bytes(range(32)))
CLIP = (Path(__file__).parents[2] / "fixtures" / "audio" / "haan_bataiye.ulaw").read_bytes()
PERSONA_ID = "0199a6f0-0000-7000-8000-000000000001"
KNOWN = CalleeContext(source="lookup", lookup_outcome="matched", contact_id=UUID(int=1), name="Asha Verma")


@pytest.fixture
async def deps(pg, minio):
    settings = engine_settings(pg, minio, bucket_recordings="kahiye-test-flow-recordings")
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


def screener() -> CompiledCall:
    config = load("screener.json")["config"] | {
        "default_persona_id": PERSONA_ID,
        "turn_profile": {"name": "pstn_c", "version": 1},
    }
    return compile_call(compile_inputs(agent=AgentConfig.model_validate(config), persona=bilingual_persona()))


def gate() -> CompiledCall:
    agent = compile_inputs().agent.model_dump(mode="json") | {"memory": {"read": True}}
    return compile_call(compile_inputs(agent=AgentConfig.model_validate(agent), callee=KNOWN))


def with_plan(call: ClaimedCall, plan: CompiledCall) -> ClaimedCall:
    texts = {
        locale: {
            key: text.model_copy(update={"text": "ab"}) if key in ("disclosure", "greeting") else text
            for key, text in fixed.items()
        }
        for locale, fixed in plan.fixed_texts.items()
    }
    return replace(call, compiled=plan.model_copy(update={"call": call.compiled.call, "fixed_texts": texts}))


async def speak_after(media: FakeMedia, script: FakeScript, requests: int) -> None:
    async with asyncio.timeout(15):
        while len(script.requests) < requests:
            await media.send_silence(0.2)
    await media.send_silence(2.5)
    await media.send_audio(CLIP)


async def converse(deps, media: FakeMedia, call: ClaimedCall, script: FakeScript, turns: list[int]) -> None:
    async def caller() -> None:
        await media.send_silence(0.6)
        for requests in turns:
            await speak_after(media, script, requests)
        async with asyncio.timeout(15):
            while not media.closed.is_set():
                await media.send_silence(0.2)

    async with asyncio.timeout(60):
        await asyncio.gather(run_call(deps, media, call), caller())


async def ended(engine, tenant: SeededTenant) -> tuple[Any, list[tuple[str, dict[str, Any]]], list[str]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        reason = await conn.scalar(select(Call.ended_reason))
        query = select(CallEvent.type, CallEvent.payload).order_by(CallEvent.seq)
        events = [(kind, payload) for kind, payload in await conn.execute(query)]
        turns = select(CallTurn.spoken_text).where(CallTurn.source == "llm").order_by(CallTurn.seq)
        spoken = list((await conn.scalars(turns)).all())
    return reason, events, spoken


def of(events: list[tuple[str, dict[str, Any]]], kind: str) -> list[dict[str, Any]]:
    return [payload for name, payload in events if name == kind]


def tool_results(script: FakeScript, index: int) -> list[Any]:
    return [json.loads(message["content"]) for message in script.requests[index].messages if message["role"] == "tool"]


async def test_flow_screener_walks_three_steps_with_the_guard(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan", "paanch saal", "agle somvaar se"],
        replies=[
            FakeTurn(tool=("go_next", {})),
            FakeTurn("kitne saal ka anubhav hai?"),
            FakeTurn(tool=("go_next", {})),
            FakeTurn(tool=("save_answers", {"years_experience": 5})),
            FakeTurn(tool=("go_next", {})),
            FakeTurn("kab se shuru kar sakte hain?"),
            FakeTurn(tool=("save_answers", {"available_from": "2026-10-19"})),
            FakeTurn(tool=("end_call", {"reason": "goals_met"})),
        ],
    )
    media, call = await fake_call(deps, script)
    await converse(deps, media, with_plan(call, screener()), script, [0, 2, 6])
    reason, events, spoken = await ended(rw_engine, tenant)
    assert reason == "goals_met" and len(script.requests) == 8
    assert [payload["node"] for payload in of(events, "node_enter")] == ["intro", "experience", "availability"]
    assert tool_results(script, 3)[-1] == {"status": "missing", "missing": ["years_experience"]}
    assert of(events, "answers_saved") == [
        {"node": "experience", "keys": ["years_experience"], "missing_required": []},
        {"node": "availability", "keys": ["available_from"], "missing_required": []},
    ]
    assert spoken == ["kitne saal ka anubhav hai?", "kab se shuru kar sakte hain?"]


async def test_take_message_saves_reads_back_and_ends_message_taken(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["sandesh chhodna hai", "Ravi, kal call kijiye", "haan"],
        replies=[
            FakeTurn(tool=("go_leave_message", {})),
            FakeTurn("aapka naam kya hai?"),
            FakeTurn(tool=("save_answers", {"caller_name": "Ravi", "text": "kal call kijiye"})),
            FakeTurn("aapne kaha, kal call kijiye. sahi hai?"),
            FakeTurn(tool=("end_call", {"reason": "goals_met"})),
        ],
    )
    media, call = await fake_call(deps, script)
    await converse(deps, media, with_plan(call, compile_call(compile_inputs(agent=flow_agent()))), script, [0, 2, 4])
    reason, events, spoken = await ended(rw_engine, tenant)
    assert reason == "message_taken"
    assert [payload["node"] for payload in of(events, "node_enter")] == ["intake", "take_message"]
    assert of(events, "answers_saved") == [
        {"node": "take_message", "keys": ["caller_name", "text"], "missing_required": []}
    ]
    assert spoken[-1] == "aapne kaha, kal call kijiye. sahi hai?"
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert (await conn.scalar(select(Call.fields))) == {
            "message": {"caller_name": "Ravi", "text": "kal call kijiye", "callback_e164": "+919000000002"}
        }


@pytest.mark.parametrize("function", ["identity_denied", "wrong_number"])
async def test_identity_denied_and_wrong_number_end_with_their_reasons(rw_engine, deps, tenant, function):
    script = FakeScript(transcripts=["nahi, main Asha nahi hoon"], replies=[FakeTurn(tool=(function, {}))])
    media, call = await fake_call(deps, script)
    await converse(deps, media, with_plan(call, gate()), script, [0])
    reason, events, _ = await ended(rw_engine, tenant)
    assert reason == function
    assert [payload["node"] for payload in of(events, "node_enter")] == ["verify_identity"]
