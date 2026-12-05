import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from compile_fixtures import compile_inputs
from engine_harness import CALL_UUID, KEY, fake_call
from factories import PLIVO_AUTH_ID
from pipecat_strict import PIPECAT_STRICT
from pydantic import SecretStr
from sqlalchemy import select
from test_builtins_conversation import (
    converse,
    deps,
    dnc_rows,
    ended,
    of,
    plivo,
    short_opener,
    speak,
    speak_after,
    tenant,
)

import kahiye.engine.session as session_module
from kahiye.compiler import compile_call
from kahiye.contracts import AgentConfig, CompiledCall, Faults
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.integrations import WebhookDelivery
from kahiye.core.models.runtime import Call, CallEvent
from kahiye.core.phone import phone_hmac
from kahiye.core.safe_http import SafeHttp
from kahiye.core.signing import SIGNATURE_HEADER, verify
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.engine.socket import ClaimedCall
from kahiye.postcall.webhooks import deliver_once
from kahiye.tenants.integrations import create_webhook_integration

pytestmark = PIPECAT_STRICT
CLIPS = Path(__file__).parents[2] / "fixtures" / "audio"
__all__ = ["deps", "plivo", "tenant"]
LONG = "pehli baat yeh hai. doosri baat yeh hai. teesri baat yeh hai. chauthi baat yeh hai."
CALLER = phone_hmac(SecretStr(KEY), "+919000000002")
KMS = LocalKms(bytes(range(32)))
URGENT = {"label": "Urgent", "e164": "+919000000004", "hours": "24x7", "urgent": True}
PATHS = {
    "tool": (["seene mein dard hai"], [FakeTurn(tool=("escalate", {"reason": "chest pain"}))]),
    "phrase": (["jaldi ambulance bulao"], [FakeTurn("ji.")]),
}


def escalation_plan(call: ClaimedCall) -> CompiledCall:
    agent = compile_inputs().agent.model_dump(mode="json") | {
        "escalation": {"enabled": True},
        "transfer": {"targets": [URGENT]},
    }
    plan = compile_call(compile_inputs(agent=AgentConfig.model_validate(agent)))
    return plan.model_copy(update={"call": call.compiled.call})


async def subscribe(engine, tenant) -> str:
    url = "https://hooks.example.test/kahiye"
    _, secret = await create_webhook_integration(engine, KMS, tenant.tenant_id, url=url, events=["call.escalated"])
    return secret


async def vetted(host: str, port: int) -> list[str]:
    return ["203.0.113.10"]


async def signed_delivery(engine, tenant, plivo, secret: str) -> dict[str, Any]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        delivery_id = (await conn.execute(select(WebhookDelivery.id))).scalar_one()
    hook = plivo.post("https://203.0.113.10/kahiye").respond(204)
    now = datetime.now(UTC)
    async with httpx.AsyncClient() as client:
        http = SafeHttp(client, resolver=vetted)
        status = await deliver_once(engine, KMS, http, tenant_id=tenant.tenant_id, delivery_id=delivery_id, now=now)
    [request] = [call.request for call in hook.calls]
    assert status == "delivered"
    assert verify(request.headers[SIGNATURE_HEADER], request.content, secret, now=int(now.timestamp()))
    return json.loads(request.content)


def urgent_jobs(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(
            "select queue_name, status from procrastinate_jobs where task_name = 'deliver' order by id"
        ).fetchall()


async def escalations(engine, tenant) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        events = (
            await conn.execute(select(CallEvent.seq, CallEvent.payload).where(CallEvent.type == "escalation"))
        ).all()
        deliveries = (await conn.execute(select(WebhookDelivery.queue, WebhookDelivery.payload_ref))).all()
    return [tuple(row) for row in events], [tuple(row) for row in deliveries]


def with_faults(call: ClaimedCall, faults: Faults) -> ClaimedCall:
    policies = call.compiled.policies.model_copy(update={"faults": faults})
    return replace(call, compiled=call.compiled.model_copy(update={"policies": policies}))


async def recording(engine, tenant) -> tuple[Any, ...]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        return tuple((await conn.execute(select(Call.recording_status, Call.recording_key))).one())


async def test_disclosure_replayed_as_caller_audio_triggers_nothing(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["placeholder", "theek hai"],
        replies=[FakeTurn("ji."), FakeTurn(tool=("end_call", {"reason": "goals_met"}))],
    )
    media, call = await fake_call(deps, script)
    texts = call.compiled.fixed_texts["hi-IN"]
    script.transcripts[0] = f"{texts['disclosure'].text} {texts['greeting'].text}"

    async def caller() -> None:
        await speak(media, "haan_bataiye")
        await speak_after(media, script, 1, "theek_hai")

    await converse(deps, media, call, caller)
    reason, events, _ = await ended(rw_engine, tenant)
    assert reason == "goals_met"
    assert [kind for kind, _ in events if kind.startswith("phrase_") or kind in ("opt_out", "recording_declined")] == []
    assert await dnc_rows(rw_engine, tenant) == [] and (await recording(rw_engine, tenant))[0] != "declined"


async def test_bot_reply_echoed_back_is_suppressed_and_the_callers_own_phrase_later_fires(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["haan bataiye", "call mat karo", "call mat karo"],
        replies=[FakeTurn(f"call mat karo bhi bol sakte hain. {LONG}"), FakeTurn("ji.")],
    )
    media, call = await fake_call(deps, script)

    def played_s() -> float:
        return sum(len(event["media"]["payload"]) * 3 // 4 for event in media.events("playAudio")) / 8000

    async def caller() -> None:
        await speak(media, "haan_bataiye")
        async with asyncio.timeout(15):
            while not script.requests:
                await media.send_silence(0.2)
            heard = played_s()
            while played_s() < heard + 1.5:
                await media.send_silence(0.1)
        await media.send_audio((CLIPS / "ji.ulaw").read_bytes())
        await speak_after(media, script, 2, "ruko_ruko")

    await converse(deps, media, short_opener(call), caller)
    reason, events, _ = await ended(rw_engine, tenant)
    assert of(events, "phrase_echo_suppressed") == [{"set": "opt_out", "phrase": "call mat karo"}]
    assert of(events, "phrase_detected") == [{"set": "opt_out", "phrase": "call mat karo"}]
    assert reason == "opt_out" and of(events, "opt_out") == [{"source": "phrase"}]
    assert await dnc_rows(rw_engine, tenant) == [(CALLER, "in_call_phrase", call.call_id)]


@pytest.mark.parametrize("said", ["कॉल मत करो", "मुझे call मत करो।"])
async def test_opt_out_phrase_writes_dnc_while_the_tool_call_is_dropped(rw_engine, deps, tenant, said):
    script = FakeScript(
        transcripts=["haan bataiye", said],
        replies=[FakeTurn(LONG, tool=("opt_out", {}))],
    )
    media, call = await fake_call(deps, script)

    async def caller() -> None:
        await speak(media, "haan_bataiye")
        async with asyncio.timeout(15):
            while not script.requests:
                await media.send_silence(0.2)
        await media.send_silence(1.0)
        await speak(media, "ruko_ruko")

    await converse(deps, media, with_faults(short_opener(call), Faults(drop_tool_calls=["opt_out"])), caller)
    reason, events, spoken = await ended(rw_engine, tenant)
    assert reason == "opt_out" and of(events, "phrase_detected") == [{"set": "opt_out", "phrase": "कॉल मत करो"}]
    assert of(events, "opt_out") == [{"source": "phrase"}]
    assert await dnc_rows(rw_engine, tenant) == [(CALLER, "in_call_phrase", call.call_id)]
    assert spoken[-1] == call.compiled.fixed_texts["hi-IN"]["opt_out_confirmation"].text
    assert [payload["name"] for payload in of(events, "fault_injected")] == ["opt_out"]
    assert all(message["role"] != "tool" for request in script.requests for message in request.messages)


async def test_tool_call_as_text_is_never_spoken_and_the_callers_opt_out_still_writes_dnc(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["mujhe call mat karo"], replies=[FakeTurn('opt_out() {"name": "opt_out"}')])
    media, call = await fake_call(deps, script)
    await converse(deps, media, short_opener(call), lambda: speak(media, "haan_bataiye"))
    reason, events, spoken = await ended(rw_engine, tenant)
    assert reason == "opt_out" and of(events, "phrase_detected") == [{"set": "opt_out", "phrase": "call mat karo"}]
    assert of(events, "tool_text_suppressed") and not [text for text in spoken if "opt_out" in text]
    assert await dnc_rows(rw_engine, tenant) == [(CALLER, "in_call_phrase", call.call_id)]


async def test_decline_phrase_discards_the_recording(rw_engine, deps, tenant):
    script = FakeScript(
        transcripts=["recording mat karo", "theek hai"],
        replies=[FakeTurn("ji, bilkul."), FakeTurn(tool=("end_call", {"reason": "goals_met"}))],
    )
    media, call = await fake_call(deps, script)

    async def caller() -> None:
        await speak(media, "haan_bataiye")
        await speak_after(media, script, 1, "theek_hai")

    await converse(deps, media, short_opener(call), caller)
    await asyncio.gather(*deps.background)
    reason, events, spoken = await ended(rw_engine, tenant)
    assert reason == "goals_met" and of(events, "recording_declined") == [{"source": "phrase"}]
    assert call.compiled.fixed_texts["hi-IN"]["recording_stopped"].text in spoken
    assert await recording(rw_engine, tenant) == ("declined", None)
    listing = deps.storage.client.list_objects_v2(Bucket=deps.settings.bucket_recordings, Prefix=str(tenant.tenant_id))
    assert listing["KeyCount"] == 0


async def test_opt_out_phrase_during_the_disclosure_writes_dnc(rw_engine, deps, tenant):
    script = FakeScript(transcripts=["mujhe call mat karo"], replies=[FakeTurn("ji.")])
    media, call = await fake_call(deps, script)
    await converse(deps, media, call, lambda: speak(media, "haan_bataiye"))
    reason, events, spoken = await ended(rw_engine, tenant)
    texts = call.compiled.fixed_texts["hi-IN"]
    assert reason == "opt_out" and of(events, "opt_out") == [{"source": "phrase"}]
    assert spoken[0] == texts["disclosure"].text and spoken[-1] == texts["opt_out_confirmation"].text
    assert await dnc_rows(rw_engine, tenant) == [(CALLER, "in_call_phrase", call.call_id)]


@pytest.mark.parametrize("path", PATHS)
async def test_escalate_defers_call_escalated_on_urgent_before_the_call_ends(
    pg, rw_engine, deps, tenant, plivo, monkeypatch, path
):
    secret = await subscribe(rw_engine, tenant)
    transfers = plivo.post(f"/v1/Account/{PLIVO_AUTH_ID}/Call/{CALL_UUID}/").respond(202, json={"api_id": "x"})
    seen: list[list[tuple[Any, ...]]] = []
    finish_call = session_module.finish_call

    async def finishing(*args: Any, **kwargs: Any) -> bool:
        seen.append(urgent_jobs(pg))
        return await finish_call(*args, **kwargs)

    monkeypatch.setattr(session_module, "finish_call", finishing)
    transcripts, replies = PATHS[path]
    script = FakeScript(transcripts=list(transcripts), replies=list(replies))
    media, call = await fake_call(deps, script)
    await converse(deps, media, short_opener(call, escalation_plan(call)), lambda: speak(media, "haan_bataiye"))
    reason, _, spoken = await ended(rw_engine, tenant)
    [(seq, payload)], deliveries = await escalations(rw_engine, tenant)
    assert reason == "escalated" and transfers.call_count == 1 and seen == [[("urgent", "todo")]]
    assert (payload["source"], payload["target"], payload["outcome"]) == (path, "Urgent", "connected")
    assert deliveries == [("urgent", {"call_id": str(call.call_id), "event_seq": seq})]
    assert spoken[-1] == call.compiled.fixed_texts["hi-IN"]["escalation_handoff"].text
    body = await signed_delivery(rw_engine, tenant, plivo, secret)
    assert body["type"] == "call.escalated" and body["data"] == {
        "call_id": str(call.call_id),
        "contact": None,
        "source": path,
        "reason": "chest pain" if path == "tool" else None,
        "phrase": "ambulance" if path == "phrase" else None,
        "target_label": "Urgent",
        "transfer_status": "connected",
    }


async def test_test_calls_insert_no_delivery(pg, rw_engine, deps, tenant, plivo):
    await subscribe(rw_engine, tenant)
    plivo.post(f"/v1/Account/{PLIVO_AUTH_ID}/Call/{CALL_UUID}/").respond(202, json={"api_id": "x"})
    transcripts, replies = PATHS["phrase"]
    script = FakeScript(transcripts=list(transcripts), replies=list(replies))
    media, call = await fake_call(deps, script)
    test_call = replace(
        call,
        compiled=call.compiled.model_copy(update={"call": call.compiled.call.model_copy(update={"is_test": True})}),
    )
    await converse(
        deps, media, short_opener(test_call, escalation_plan(test_call)), lambda: speak(media, "haan_bataiye")
    )
    events, deliveries = await escalations(rw_engine, tenant)
    assert len(events) == 1 and deliveries == [] and urgent_jobs(pg) == []
