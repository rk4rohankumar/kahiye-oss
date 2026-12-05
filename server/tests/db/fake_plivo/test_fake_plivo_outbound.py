import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from typing import Any
from uuid import UUID

import httpx
import procrastinate
import psycopg
import pytest
import respx
from api_harness import make_api_deps
from engine_harness import (
    CALLEE,
    VOICE_BASE,
    SeededTenant,
    engine_deps,
    engine_settings,
    outside_the_midnight_gap,
    seed_outbound_tenant,
)
from factories import PLIVO_AUTH_ID, ensure_bucket
from live_server import serve
from pipecat_strict import PIPECAT_STRICT
from plivo_forms import NO_ANSWER
from plivo_sim import (
    REQUEST_UUIDS,
    BriefSpeech,
    MakeCalls,
    PlivoSim,
    SimSocket,
    events,
    jobs,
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
from psycopg.types.json import Jsonb

from kahiye.api.app import create_app as create_api_app
from kahiye.audio import prerender_tenant
from kahiye.contracts import AgentConfig, config_hash
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms
from kahiye.core.tokens import verify_token
from kahiye.engine.app import create_app
from kahiye.engine.deps import EngineDeps
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeTurn
from kahiye.engine.replica import replica_running
from kahiye.jobs import app as jobs_app
from kahiye.telephony.plivo.applications import PLIVO_API_BASE
from kahiye.tenants.api_keys import create_api_key

pytestmark = PIPECAT_STRICT
KMS = LocalKms(bytes(range(32)))
REPLICAS = ("h1a", "h2a")
RECORDINGS = "kahiye-test-fake-plivo-outbound-recordings"
CALL_UUID = "00000000-0000-4000-8000-000000000001"
SECOND_INSTRUCTIONS = "Naya version: sirf naye niyam maano."
HANGUP_XML = '<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>'


class Harness:
    def __init__(
        self,
        replicas: dict[str, tuple[EngineDeps, int]],
        api: httpx.AsyncClient,
        make_calls: MakeCalls,
        hangups: respx.Route,
    ):
        self.replicas, self.api, self.make_calls, self.hangups = replicas, api, make_calls, hangups
        self.sim = PlivoSim({name: port for name, (_, port) in replicas.items()})
        self.script = FakeScript()

    def use(self, script: FakeScript) -> None:
        self.script = script
        for deps, _ in self.replicas.values():
            deps.providers = FakeProviders(script)


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    return await seed_outbound_tenant(rw_engine, KMS)


@pytest.fixture
async def harness(pg, minio, rw_engine, auth_engine, tenant) -> AsyncIterator[Harness]:
    with respx.mock(assert_all_called=False) as plivo:
        plivo.route(host="127.0.0.1").pass_through()
        hangups = plivo.delete(url__regex=rf"^{PLIVO_API_BASE}/v1/Account/{PLIVO_AUTH_ID}/Call/[0-9a-f-]+/$")
        hangups.respond(204)
        make_calls = MakeCalls(plivo)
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
            connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
            api_jobs = await stack.enter_async_context(jobs_app.with_connector(connector).open_async())
            api_deps = make_api_deps(pg, rw_engine, auth_engine, api_jobs)
            transport = httpx.ASGITransport(create_api_app(api_deps.settings, deps=api_deps))
            api = await stack.enter_async_context(
                httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000")
            )
            harness = Harness(replicas, api, make_calls, hangups)
            stack.push_async_callback(harness.sim.aclose)
            yield harness


async def requested(harness: Harness, rw_engine, tenant: SeededTenant) -> dict[str, Any]:
    key = await create_api_key(rw_engine, tenant.tenant_id, name="test", scopes=("calls:write",), env="test")
    headers = {"Authorization": f"Bearer {key.token}", "Idempotency-Key": "idem-0001"}
    response = await harness.api.post("/v1/calls", json={"to": CALLEE}, headers=headers)
    assert response.status_code == 202, response.text
    return response.json()


async def dialled(harness: Harness, pg, rw_engine, tenant: SeededTenant) -> tuple[dict[str, Any], dict[str, Any]]:
    accepted = await requested(harness, rw_engine, tenant)
    await outside_the_midnight_gap()
    await run_worker(pg, "dialer", engine_settings(pg))
    [placed] = harness.make_calls.placed
    return accepted, placed


def other_replica(replica: str) -> str:
    [other] = [name for name in REPLICAS if name != replica]
    return other


async def connected(harness: Harness, placed: dict[str, Any], replica: str) -> tuple[SimSocket, float]:
    began = time.monotonic()
    answer = await harness.sim.answer_outbound(
        placed["answer_url"], CALL_UUID, request_uuid=REQUEST_UUIDS[0], via=other_replica(replica)
    )
    assert answer.status_code == 200, answer.text
    named, path = harness.sim.stream_url(answer.text)
    assert named == replica
    sock = await harness.sim.connect(path)
    await sock.send_start(CALL_UUID)
    return sock, began


def publish_second_version(pg, tenant: SeededTenant) -> UUID:
    version_id = new_id()
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        found = conn.execute(
            "select agent_id, config from app.agent_versions where id = %s", (tenant.agent_version_id,)
        ).fetchone()
        assert found is not None
        agent_id, config = found
        second = AgentConfig.model_validate(config | {"instructions": SECOND_INSTRUCTIONS})
        conn.execute(
            "insert into app.agent_versions (id, tenant_id, agent_id, version_no, config, config_hash)"
            " values (%s, %s, %s, 2, %s, %s)",
            (
                version_id,
                tenant.tenant_id,
                agent_id,
                Jsonb(second.model_dump(mode="json")),
                config_hash(second),
            ),
        )
        conn.execute("update app.agents set current_version_id = %s where id = %s", (version_id, agent_id))
    return version_id


def snapshot_agent_version(pg, call_id: str) -> str:
    with psycopg.connect(pg.superuser_dsn) as conn:
        [(version,)] = conn.execute(
            "select compiled->'versions'->>'agent_version_id' from app.call_snapshots where call_id = %s", (call_id,)
        ).fetchall()
    return version


async def test_outbound_call_from_api_to_hangup(pg, rw_engine, tenant, harness):
    harness.use(
        FakeScript(transcripts=["haan bataiye", "theek hai"], replies=[FakeTurn("ji, bataiye."), FakeTurn("ji.")])
    )
    accepted, placed = await dialled(harness, pg, rw_engine, tenant)
    token = placed["answer_url"].rsplit("/", 1)[1]
    assert placed == {
        "from": "919000000001",
        "to": "919000000002",
        "answer_url": f"{VOICE_BASE}/plivo/answer/outbound/{token}",
        "answer_method": "POST",
        "hangup_url": f"{VOICE_BASE}/plivo/hangup/{token}",
        "hangup_method": "POST",
        "ring_timeout": 30,
        "time_limit": 660,
    }
    claims = verify_token(harness.replicas["h1a"][0].settings, token, purpose="callback", now=time.time())
    assert str(claims.call_id) == accepted["id"]
    dialing = await the_call(rw_engine, tenant)
    assert (dialing.status, dialing.carrier_request_id) == ("dialing", REQUEST_UUIDS[0])
    replica = dialing.engine_replica
    assert replica in REPLICAS

    sock, began = await connected(harness, placed, replica)
    await until_playing(sock, 0)
    assert time.monotonic() - began >= 1.5
    await until_quiet(sock)
    for clip_name in ("haan_bataiye", "theek_hai"):
        before = len(sock.events("playAudio"))
        await say(sock, clip_name)
        await until_playing(sock, before)
        await until_quiet(sock)
    await sock.close()
    await until_row(rw_engine, tenant, lambda row: row.recording_status == "uploaded")
    hangup = await harness.sim.hangup_outbound(placed["hangup_url"], CALL_UUID, request_uuid=REQUEST_UUIDS[0])
    assert hangup.status_code == 200
    await run_worker(pg, "postcall", engine_settings(pg))

    row = await the_call(rw_engine, tenant)
    assert (row.direction, row.status, row.ended_reason, row.engine_replica) == (
        "outbound",
        "ended",
        "callee_hangup",
        replica,
    )
    assert (row.carrier_request_id, row.carrier_call_id) == (REQUEST_UUIDS[0], CALL_UUID)
    assert row.placed_at <= row.answered_at and row.media_started_at and row.ended_at
    assert (row.billable_seconds, row.carrier_cause_code) == (120, "4000")
    assert 0 <= row.latency["answer_webhook_ms"] <= 1800
    assert row.latency["ttfa_ms"] >= 1500 and 0 < row.latency["turn_p50"] <= row.latency["turn_p95"]
    assert (row.compliance_snapshot["outcome"], row.compliance_snapshot["reason_code"]) == ("allowed", None)
    assert (row.requested_by_kind, row.idempotency_key, row.post_call_status) == ("api_key", "idem-0001", "done")
    kinds = dict(await events(rw_engine, tenant))
    assert kinds["disclosure_played"]["source"] == "cache" and "disclosure_cache_miss" not in kinds
    users = [text for role, _, text, _ in await turns(rw_engine, tenant) if role == "user"]
    assert users == ["haan bataiye", "theek hai"]
    deps, _ = harness.replicas[replica]
    assert deps.storage.client.head_object(Bucket=RECORDINGS, Key=row.recording_key)["ContentLength"] > 44
    assert slots(pg) == [(replica, "completed")]
    assert jobs(pg) == [("dial", "succeeded"), ("postcall", "succeeded")]
    assert harness.hangups.call_count == 1


async def test_socket_opened_immediately_after_answer_uses_the_pinned_agent(pg, rw_engine, tenant, harness):
    harness.use(FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji.")]))
    accepted, placed = await dialled(harness, pg, rw_engine, tenant)
    dialing = await the_call(rw_engine, tenant)
    assert dialing.status == "dialing"
    second = publish_second_version(pg, tenant)
    sock, _ = await connected(harness, placed, dialing.engine_replica)
    await until_playing(sock, 0)
    await until_quiet(sock)
    await say(sock, "haan_bataiye")

    async def asked() -> bool:
        return bool(harness.script.requests)

    await until(asked)
    await sock.close()
    await until_row(rw_engine, tenant, lambda row: row.status == "ended")

    row = await the_call(rw_engine, tenant)
    assert row.agent_version_id == tenant.agent_version_id != second
    assert snapshot_agent_version(pg, accepted["id"]) == str(tenant.agent_version_id)
    first = harness.script.requests[0]
    assert first.system is not None and SECOND_INSTRUCTIONS not in first.system
    with psycopg.connect(pg.superuser_dsn) as conn:
        [(instructions,)] = conn.execute(
            "select config->>'instructions' from app.agent_versions where id = %s", (tenant.agent_version_id,)
        ).fetchall()
    assert instructions in first.system


async def test_unanswered_outbound_call_ends_not_connected(pg, rw_engine, tenant, harness):
    _, placed = await dialled(harness, pg, rw_engine, tenant)
    replica = (await the_call(rw_engine, tenant)).engine_replica
    hangup = await harness.sim.hangup_outbound(
        placed["hangup_url"], CALL_UUID, request_uuid=REQUEST_UUIDS[0], **NO_ANSWER
    )
    assert hangup.status_code == 200
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.post_call_status, row.billable_seconds) == (
        "not_connected",
        "no_answer",
        None,
        0,
    )
    assert (row.carrier_request_id, row.carrier_call_id, row.answered_at) == (REQUEST_UUIDS[0], CALL_UUID, None)
    assert slots(pg) == [(replica, "not_connected")]
    assert jobs(pg) == [("dial", "succeeded")]
    assert await events(rw_engine, tenant) == []


async def test_outbound_answer_replay_is_hung_up(pg, rw_engine, tenant, harness):
    harness.use(FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji.")]))
    _, placed = await dialled(harness, pg, rw_engine, tenant)
    replica = (await the_call(rw_engine, tenant)).engine_replica
    sock, _ = await connected(harness, placed, replica)
    await until_playing(sock, 0)
    replay = await harness.sim.answer_outbound(placed["answer_url"], CALL_UUID, request_uuid=REQUEST_UUIDS[0])
    assert (replay.status_code, replay.text) == (200, HANGUP_XML)
    await until_quiet(sock)
    before = len(sock.events("playAudio"))
    await say(sock, "haan_bataiye")
    await until_playing(sock, before)
    await sock.close()
    await until_row(rw_engine, tenant, lambda row: row.status == "ended")
    row = await the_call(rw_engine, tenant)
    assert (row.ended_reason, row.carrier_call_id) == ("callee_hangup", CALL_UUID)
    assert [kind for kind, _ in await events(rw_engine, tenant)].count("call_ended") == 1
    assert slots(pg) == [(replica, "completed")]
