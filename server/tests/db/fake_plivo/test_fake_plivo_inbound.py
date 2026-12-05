import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack

import httpx
import procrastinate
import pytest
import respx
from api_harness import make_api_deps
from engine_harness import SeededTenant, engine_deps, engine_settings, seed_inbound_tenant
from factories import PLIVO_AUTH_ID, ensure_bucket
from live_server import serve
from pipecat_strict import PIPECAT_STRICT
from plivo_sim import (
    BriefSpeech,
    PlivoSim,
    events,
    jobs,
    playaudio_bytes,
    run_worker,
    say,
    slots,
    the_call,
    turns,
    until,
    until_playing,
    until_quiet,
    until_row,
)
from sqlalchemy import select, update
from websockets.exceptions import InvalidStatus

from kahiye.api.app import create_app as create_api_app
from kahiye.audio import prerender_tenant
from kahiye.compiler import load_platform_texts
from kahiye.contracts import Faults
from kahiye.core.audit import SYSTEM
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call, CallSnapshot
from kahiye.core.models.telephony import PhoneNumber
from kahiye.engine.app import create_app
from kahiye.engine.deps import EngineDeps
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeTurn
from kahiye.engine.replica import replica_running
from kahiye.jobs import app as jobs_app
from kahiye.telephony.plivo.applications import PLIVO_API_BASE
from kahiye.tenants import configs
from kahiye.tenants.api_keys import create_api_key

pytestmark = PIPECAT_STRICT
KMS = LocalKms(bytes(range(32)))
REPLICAS = ("h1a", "h2a")
RECORDINGS = "kahiye-test-fake-plivo-recordings"
CALL_UUID = "00000000-0000-4000-8000-000000000001"
LONG_REPLY = "pehli baat yeh hai. doosri baat yeh hai. teesri baat yeh hai. chauthi baat yeh hai."


class Harness:
    def __init__(self, replicas: dict[str, tuple[EngineDeps, int]], hangups: respx.Route, plivo: respx.MockRouter):
        self.replicas, self.hangups, self.plivo = replicas, hangups, plivo
        self.sim = PlivoSim({name: port for name, (_, port) in replicas.items()})

    def use(self, script: FakeScript) -> None:
        for deps, _ in self.replicas.values():
            deps.providers = FakeProviders(script)


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    return await seed_inbound_tenant(rw_engine, KMS)


@pytest.fixture
async def harness(pg, minio, tenant) -> AsyncIterator[Harness]:
    with respx.mock(assert_all_called=False) as plivo:
        plivo.route(host="127.0.0.1").pass_through()
        hangups = plivo.delete(url__regex=rf"^{PLIVO_API_BASE}/v1/Account/{PLIVO_AUTH_ID}/Call/[0-9a-f-]+/$")
        hangups.respond(204)
        async with AsyncExitStack() as stack:
            replicas: dict[str, tuple[EngineDeps, int]] = {}
            for name in REPLICAS:
                settings = engine_settings(pg, minio, replica_id=name, bucket_recordings=RECORDINGS)
                for bucket in ("audio_cache", "recordings"):
                    ensure_bucket(settings, bucket)
                deps = await stack.enter_async_context(engine_deps(settings))
                await stack.enter_async_context(replica_running(deps))
                replicas[name] = (deps, await stack.enter_async_context(serve(create_app(settings, deps=deps))))
            deps, _ = replicas["h1a"]
            assert (await prerender_tenant(deps.db, deps.storage, BriefSpeech(), tenant.tenant_id)).rendered == 9

            async def ready() -> bool:
                return all(opened.replica.state == "ready" for opened, _ in replicas.values())

            await until(ready)
            harness = Harness(replicas, hangups, plivo)
            stack.push_async_callback(harness.sim.aclose)
            yield harness


async def answered(harness: Harness) -> tuple[str, str, str]:
    answer = await harness.sim.answer(CALL_UUID)
    assert answer.status_code == 200, answer.text
    replica, path = harness.sim.stream_url(answer.text)
    return replica, path, harness.sim.status_callback_url(answer.text)


async def test_inbound_call_on_captured_frames(pg, rw_engine, tenant, harness):
    harness.use(
        FakeScript(transcripts=["haan bataiye", "ruko ruko ek minat"], replies=[FakeTurn(LONG_REPLY), FakeTurn("ji.")])
    )
    replica, path, _ = await answered(harness)
    assert replica in REPLICAS
    sock = await harness.sim.connect(path)
    await sock.send_start(CALL_UUID)
    await until_playing(sock, 0)
    await until_quiet(sock)
    before = len(sock.events("playAudio"))
    await say(sock, "haan_bataiye")
    await until_playing(sock, before)
    await sock.send_silence(1.5)
    await say(sock, "ruko_ruko")
    await until_quiet(sock)
    await sock.close()
    ended = await until_row(rw_engine, tenant, lambda row: row.recording_status == "uploaded")
    hangup = await harness.sim.hangup(CALL_UUID)
    assert hangup.status_code == 200
    await run_worker(pg, "postcall")

    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.is_test, row.engine_replica) == ("ended", "callee_hangup", False, replica)
    assert row.answered_at and row.media_started_at and row.ended_at
    assert (row.billable_seconds, row.carrier_cause_code) == (30, "4000")
    assert row.post_call_status == "done" and ended.recording_key == row.recording_key
    assert 0 <= row.latency["answer_webhook_ms"] <= 1800 and row.latency["ttfa_ms"] > 0
    assert row.latency["interruptions"] == 1 and len(sock.events("clearAudio")) >= 1
    disclosure = dict(await events(rw_engine, tenant))["disclosure_played"]
    assert (disclosure["source"], disclosure["locale"]) == ("cache", "hi-IN")
    rows = await turns(rw_engine, tenant)
    assert [row[:2] for row in rows[:2]] == [("assistant", "system")] * 2
    assert ("user", "user", "haan bataiye", False) in rows
    [interrupted] = [turn for turn in rows if turn[3]]
    assert interrupted[:2] == ("assistant", "llm") and LONG_REPLY.startswith(interrupted[2])
    deps, _ = harness.replicas[replica]
    tags = deps.storage.client.get_object_tagging(Bucket=RECORDINGS, Key=row.recording_key)["TagSet"]
    assert tags == [{"Key": "kahiye-retention", "Value": "90d"}]
    assert slots(pg) == [(replica, "completed")]
    assert jobs(pg) == [("postcall", "succeeded")]
    assert harness.hangups.call_count == 1


async def test_caller_hangup_mid_turn_finalises_exactly_once(pg, rw_engine, tenant, harness):
    harness.use(FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn(LONG_REPLY)]))
    replica, path, _ = await answered(harness)
    sock = await harness.sim.connect(path)
    await sock.send_start(CALL_UUID)
    await until_playing(sock, 0)
    await until_quiet(sock)
    before = len(sock.events("playAudio"))
    await say(sock, "haan_bataiye")
    await until_playing(sock, before)
    await sock.send_silence(1.0)
    await sock.close()
    await until_row(rw_engine, tenant, lambda row: row.status == "ended")
    assert (await harness.sim.hangup(CALL_UUID, BillDuration="12")).status_code == 200
    row = await the_call(rw_engine, tenant)
    assert (row.ended_reason, row.post_call_status, row.billable_seconds) == ("callee_hangup", "pending", 12)
    assert [kind for kind, _ in await events(rw_engine, tenant) if kind == "call_ended"] == ["call_ended"]
    assert dict(await events(rw_engine, tenant))["call_ended"] == {"ended_reason": "callee_hangup", "source": "engine"}
    assert slots(pg) == [(replica, "completed")]
    assert jobs(pg) == [("postcall", "todo")]


async def test_socket_sent_to_the_wrong_replica_is_rejected(pg, rw_engine, tenant, harness):
    replica, path, _ = await answered(harness)
    [other] = [name for name in REPLICAS if name != replica]
    with pytest.raises(InvalidStatus) as refusal:
        await harness.sim.connect(path, via=other)
    assert refusal.value.response.status_code == 403
    assert (await the_call(rw_engine, tenant)).status == "answering"
    sock = await harness.sim.connect(path)
    await sock.send_start(CALL_UUID)
    row = await until_row(rw_engine, tenant, lambda row: row.status == "in_progress")
    assert row.engine_replica == replica and row.media_started_at is not None
    await sock.close()
    await until_row(rw_engine, tenant, lambda row: row.status == "ended")
    assert slots(pg) == [(replica, "completed")]


async def test_unknown_number_is_hung_up(rw_engine, tenant, harness):
    answer = await harness.sim.answer(CALL_UUID, to="919000000009")
    assert (answer.status_code, answer.text) == (
        200,
        '<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>',
    )
    assert await the_call(rw_engine, tenant) is None


async def test_stream_status_callbacks_are_accepted(harness):
    _, _, callback = await answered(harness)
    for event in ("StartStream", "ClearedAudio"):
        response = await harness.sim.stream_status(
            callback, event, call_uuid=CALL_UUID, stream_id="11111111-1111-4111-8111-111111111101"
        )
        assert (response.status_code, response.text) == (200, "")


async def test_provider_failure_ends_in_provider_error(pg, rw_engine, tenant, harness):
    harness.use(FakeScript(stt_fail_at_s=2.0))
    replica, path, _ = await answered(harness)
    sock = await harness.sim.connect(path)
    await sock.send_start(CALL_UUID)
    row = await until_row(rw_engine, tenant, lambda row: row.status == "ended")
    await sock.close()
    assert (row.ended_reason, row.post_call_status) == ("provider_error", "pending")
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        compiled = await conn.scalar(select(CallSnapshot.compiled))
    assert compiled is not None
    texts = compiled["fixed_texts"]["hi-IN"]
    deps, _ = harness.replicas[replica]
    apology, closing = (deps.storage.get("audio_cache", texts[name]["audio_key"]) for name in ("apology", "closing"))
    assert len(apology) == len(closing) == 4000
    assert playaudio_bytes(sock.events("playAudio")).replace(b"\xff", b"").endswith(apology + closing)
    [error] = [payload for kind, payload in await events(rw_engine, tenant) if kind == "error"]
    assert error["kind"] == "provider" and error["message"].startswith("FakeSTT#")
    assert ("call_ended", {"ended_reason": "provider_error", "source": "engine"}) in await events(rw_engine, tenant)
    assert slots(pg) == [(replica, "completed")]
    assert jobs(pg) == [("postcall", "todo")]
    assert harness.hangups.call_count == 1


async def test_number_column_fault_reaches_an_inbound_call(pg, rw_engine, tenant, harness):
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        number = PhoneNumber.id == tenant.phone_number_id
        await conn.execute(update(PhoneNumber).where(number).values(test_faults={"stt_fail_after_s": 1}))
    harness.use(FakeScript())
    replica, path, _ = await answered(harness)
    sock = await harness.sim.connect(path)
    await sock.send_start(CALL_UUID)
    row = await until_row(rw_engine, tenant, lambda row: row.status == "ended")
    await sock.close()
    assert row.ended_reason == "provider_error"
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        compiled = await conn.scalar(select(CallSnapshot.compiled))
    assert compiled is not None and Faults.model_validate(compiled["policies"]["faults"]) == Faults(stt_fail_after_s=1)
    deps, _ = harness.replicas[replica]
    apology = deps.storage.get("audio_cache", compiled["fixed_texts"]["hi-IN"]["apology"]["audio_key"])
    assert apology in playaudio_bytes(sock.events("playAudio")).replace(b"\xff", b"")
    recorded = await events(rw_engine, tenant)
    assert [payload["field"] for kind, payload in recorded if kind == "fault_injected"] == ["stt_fail_after_s"]
    assert ("call_ended", {"ended_reason": "provider_error", "source": "engine"}) in recorded


async def test_preview_equals_the_snapshot_of_the_fake_plivo_call(pg, rw_engine, auth_engine, tenant, harness):
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    async with jobs_app.with_connector(connector).open_async() as job_app:
        [starter] = [row for row in await configs.list_configs(rw_engine, tenant.tenant_id, "agent")]
        draft = starter.draft_config | {"instructions": "Version two: answer one question, then say goodbye."}
        await configs.put_draft(
            rw_engine, tenant.tenant_id, "agent", starter.id, if_match=1, config=draft, actor=SYSTEM
        )
        await configs.publish(
            rw_engine,
            job_app,
            tenant.tenant_id,
            "agent",
            starter.id,
            if_match=2,
            platform=load_platform_texts(),
            actor=SYSTEM,
        )
        await answered(harness)
        async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
            call = (await conn.execute(select(Call))).one()
            snapshot = await conn.scalar(select(CallSnapshot.compiled))
        key = await create_api_key(rw_engine, tenant.tenant_id, name="preview", scopes=("config:write",), env="test")
        deps, _ = harness.replicas["h1a"]
        api = make_api_deps(pg, rw_engine, auth_engine, job_app, settings=deps.settings, clock=lambda: call.answered_at)
        transport = httpx.ASGITransport(create_api_app(api.settings, deps=api))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            response = await client.post(
                "/v1/preview/call",
                json={
                    "direction": "inbound",
                    "phone_number_id": str(call.phone_number_id),
                    "from_e164": call.from_e164,
                    "to_e164": call.to_e164,
                },
                headers={"Authorization": f"Bearer {key.token}"},
            )
    assert response.status_code == 200, response.text
    assert snapshot is not None
    preview = response.json()["compiled"]
    assert preview["versions"]["agent_version_id"] == str(call.agent_version_id)
    assert preview["call"].pop("id") != snapshot["call"].pop("id")
    assert preview == snapshot


async def test_recording_declined_leaves_no_object(pg, rw_engine, tenant, harness):
    harness.use(FakeScript(transcripts=["recording mat karo"], replies=[FakeTurn("ji, bilkul.")]))
    replica, path, _ = await answered(harness)
    sock = await harness.sim.connect(path)
    await sock.send_start(CALL_UUID)
    await until_playing(sock, 0)
    await until_quiet(sock)
    before = len(sock.events("playAudio"))
    await say(sock, "haan_bataiye")
    await until_playing(sock, before)
    await until_quiet(sock)
    await sock.close()
    row = await until_row(rw_engine, tenant, lambda row: row.status == "ended")
    deps, _ = harness.replicas[replica]
    await asyncio.gather(*deps.background)
    assert (row.recording_status, row.recording_key) == ("declined", None)
    assert ("recording_declined", {"source": "phrase"}) in await events(rw_engine, tenant)
    listing = deps.storage.client.list_objects_v2(Bucket=RECORDINGS, Prefix=str(tenant.tenant_id))
    assert listing["KeyCount"] == 0
