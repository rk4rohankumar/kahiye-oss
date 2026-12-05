import asyncio
import re
import time
from dataclasses import replace
from datetime import timedelta
from typing import Any

import httpx
import psycopg
import pytest
import respx
from callee_world import PINNED_URL, configure_lookup, contacts, gate_on, lookup_client
from engine_harness import (
    VOICE_BASE,
    SeededTenant,
    engine_client,
    engine_deps,
    engine_settings,
    post_signed,
    seed_inbound_tenant,
)
from factories import ensure_bucket, heartbeat, insert_call
from plivo_forms import answer_form, sign_post
from sqlalchemy import Row, select, update
from structlog.testing import capture_logs

import kahiye.engine.answer as answer
from kahiye.callsetup import PrepareRefused
from kahiye.contracts import CompiledCall, config_hash
from kahiye.core.db import create_engine, tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call, CallSnapshot
from kahiye.core.storage import busy_wav_key
from kahiye.core.tokens import mint_token, verify_token
from kahiye.engine.app import create_app
from kahiye.postcall import finish_call

KMS = LocalKms(bytes(range(32)))
CALL_UUID = "00000000-0000-4000-8000-000000000001"
OTHER_UUID = "00000000-0000-4000-8000-000000000002"
HEADER = '<?xml version="1.0" encoding="UTF-8"?>'
STREAM = re.compile(
    r'<Stream bidirectional="true" keepCallAlive="true" audioTrack="inbound" contentType="audio/x-mulaw;rate=8000"'
    r' streamTimeout="(\d+)" statusCallbackUrl="https://voice\.example\.test/plivo/stream-status/(v1\.[\w.-]+)"'
    r' statusCallbackMethod="POST">wss://voice\.example\.test/ws/plivo/(\w+)/(v1\.[\w.-]+)</Stream></Response>$'
)
BUSY = f'{HEADER}<Response><Dial callerId="919000000001"><Number>919000000003</Number></Dial></Response>'
HANGUP = f"{HEADER}<Response><Hangup/></Response>"


@pytest.fixture
async def deps(pg):
    async with engine_deps(engine_settings(pg)) as deps:
        yield deps


@pytest.fixture
async def client(deps):
    async with engine_client(deps) as client:
        yield client


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    return await seed_inbound_tenant(rw_engine, KMS)


@pytest.fixture
async def ready(rw_engine) -> None:
    await heartbeat(rw_engine, "local", cap=6)


async def answer_call(client: httpx.AsyncClient, call_uuid: str = CALL_UUID, **form: Any) -> httpx.Response:
    return await post_signed(client, "/plivo/answer", answer_form(call_uuid, **form))


async def call_rows(engine, tenant: SeededTenant) -> list[Row[Any]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        return list((await conn.execute(select(Call).order_by(Call.created_at))).all())


def slots(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(
            "select call_id, replica_id, release_reason from app.engine_slots order by reserved_at"
        ).fetchall()


def jobs(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute("select task_name from procrastinate_jobs").fetchall()


async def test_admitted_call_is_answered_with_stream_xml(pg, rw_engine, deps, client, tenant, ready):
    response = await answer_call(client)
    assert (response.status_code, response.headers["content-type"]) == (200, "application/xml")
    assert response.text.startswith(f"{HEADER}<Response><Stream ")
    match = STREAM.search(response.text)
    assert match is not None
    timeout, callback, replica, media = match.groups()
    assert (timeout, replica) == ("660", "local")
    [row] = await call_rows(rw_engine, tenant)
    now = time.time()
    media_claims = verify_token(deps.settings, media, purpose="media", now=now)
    callback_claims = verify_token(deps.settings, callback, purpose="callback", now=now)
    assert (media_claims.call_id, media_claims.tenant_id, callback_claims.call_id) == (row.id, tenant.tenant_id, row.id)
    assert 55 <= media_claims.exp - now <= 60 and 1585 <= callback_claims.exp - now <= 1590
    assert (row.status, row.direction, row.carrier_call_id, row.engine_replica) == (
        "answering",
        "inbound",
        CALL_UUID,
        "local",
    )
    assert (row.from_e164, row.to_e164, row.phone_number_id) == (
        "+919000000002",
        "+919000000001",
        tenant.phone_number_id,
    )
    assert (row.agent_version_id, row.persona_version_id) == (tenant.agent_version_id, tenant.persona_version_id)
    assert row.answered_at is not None and row.post_call_status is None
    assert row.routing_trace["chosen"] == {
        "source": "tenant_default",
        "rank": 5,
        "agent_version_id": str(tenant.agent_version_id),
        "persona_version_id": str(tenant.persona_version_id),
        "language": "hi-IN",
    }
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        snapshot = (await conn.execute(select(CallSnapshot))).one()
    compiled = CompiledCall.model_validate(snapshot.compiled)
    assert (snapshot.call_id, snapshot.config_hash, snapshot.plan_schema_version) == (row.id, config_hash(compiled), 1)
    assert (compiled.call.id, compiled.call.direction, compiled.policies.limits.max_duration_s) == (
        row.id,
        "inbound",
        600,
    )
    assert row.compliance_snapshot == {
        "purpose": "service",
        "recording": True,
        "disclosure_template_version": compiled.compliance.disclosure_template_version,
        "outcome": "allowed",
        "reason_code": None,
        "warnings": [],
    }
    assert slots(pg) == [(row.id, "local", None)]
    assert jobs(pg) == []


async def test_answer_with_a_bad_signature_is_403_with_no_body(pg, rw_engine, client, tenant, ready):
    form = answer_form(CALL_UUID)
    for headers in (
        sign_post(VOICE_BASE + "/plivo/answer", form, token="rotated-token"),
        sign_post("http://127.0.0.1:8101/plivo/answer", form),
        {},
    ):
        response = await client.post("/plivo/answer", data=form, headers=headers)
        assert (response.status_code, response.content) == (403, b"")
    tampered = await client.post(
        "/plivo/answer", data=form | {"From": "919000000009"}, headers=sign_post(VOICE_BASE + "/plivo/answer", form)
    )
    assert tampered.status_code == 403
    assert await call_rows(rw_engine, tenant) == []
    assert slots(pg) == []


async def test_unknown_number_gets_hangup_xml_and_an_error_log(rw_engine, client, tenant, ready):
    with capture_logs() as logs:
        unknown = await answer_call(client, to="919000000009")
        outbound = await post_signed(client, "/plivo/answer", answer_form(OTHER_UUID) | {"Direction": "outbound"})
        empty = await answer_call(client, "00000000-0000-4000-8000-000000000003", to="")
    assert [(r.status_code, r.text) for r in (unknown, outbound, empty)] == [(200, HANGUP)] * 3
    assert [(log["event"], log["log_level"]) for log in logs] == [("unknown_number", "error")] * 3
    assert await call_rows(rw_engine, tenant) == []


@pytest.mark.parametrize("status", ["suspended", "frozen"])
async def test_suspended_tenant_gets_busy_xml_and_a_rejected_row(pg, rw_engine, client, ready, status):
    tenant = await seed_inbound_tenant(rw_engine, KMS, status=status)
    response = await answer_call(client)
    assert (response.status_code, response.text) == (200, BUSY)
    [row] = await call_rows(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.engine_replica, row.post_call_status, row.carrier_call_id) == (
        "rejected",
        "tenant_suspended",
        None,
        None,
        CALL_UUID,
    )
    assert row.ended_at is not None and row.answered_at is None
    assert slots(pg) == []


async def test_tenant_at_its_concurrency_limit_gets_busy_capacity(pg, rw_engine, client, ready):
    tenant = await seed_inbound_tenant(rw_engine, KMS, max_concurrent_calls=1)
    busy_call = await insert_call(rw_engine, tenant.tenant_id, direction="outbound", status="dialing")
    assert (await answer_call(client)).text == BUSY
    rejected = [row for row in await call_rows(rw_engine, tenant) if row.carrier_call_id == CALL_UUID]
    assert [(row.status, row.ended_reason) for row in rejected] == [("rejected", "capacity")]
    assert slots(pg) == []
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(update(Call).where(Call.id == busy_call).values(status="routing"))
    assert STREAM.search((await answer_call(client, OTHER_UUID)).text)


async def test_no_ready_replica_gets_busy_capacity(pg, rw_engine, client, tenant):
    assert (await answer_call(client)).text == BUSY
    [row] = await call_rows(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.engine_replica) == ("rejected", "capacity", None)
    assert slots(pg) == []


async def test_busy_without_a_human_line_hangs_up(rw_engine, client, ready):
    tenant = await seed_inbound_tenant(rw_engine, KMS, fallback=None, status="suspended")
    assert (await answer_call(client)).text == HANGUP
    [row] = await call_rows(rw_engine, tenant)
    assert (row.status, row.ended_reason) == ("rejected", "tenant_suspended")


async def test_replayed_answer_returns_the_same_replica_with_a_fresh_token(pg, rw_engine, deps, client, tenant, ready):
    first = STREAM.search((await answer_call(client)).text)
    await heartbeat(rw_engine, "h1b", cap=6)
    answered_at = deps.clock()
    deps.clock = lambda: answered_at + timedelta(seconds=5)
    second = STREAM.search((await answer_call(client)).text)
    assert first is not None and second is not None
    assert (second.group(3), second.group(1)) == ("local", "660")
    assert second.group(4) != first.group(4) and second.group(2) != first.group(2)
    [row] = await call_rows(rw_engine, tenant)
    claims = verify_token(deps.settings, second.group(4), purpose="media", now=time.time())
    assert (claims.call_id, row.status) == (row.id, "answering")
    assert slots(pg) == [(row.id, "local", None)]


async def test_replayed_rejected_answer_is_busy_again(pg, rw_engine, client, tenant):
    assert (await answer_call(client)).text == BUSY
    await heartbeat(rw_engine, "local", cap=6)
    assert (await answer_call(client)).text == BUSY
    [row] = await call_rows(rw_engine, tenant)
    assert (row.status, row.ended_reason) == ("rejected", "capacity")
    assert slots(pg) == []


async def test_admission_commits_before_prepare_so_the_slot_lock_is_released(
    monkeypatch, pg, rw_engine, client, tenant, ready
):
    held, release = asyncio.Event(), asyncio.Event()
    real = answer.prepare_call

    async def held_first(db, inputs, **kwargs):
        if inputs.carrier_call_id == CALL_UUID:
            held.set()
            await release.wait()
        return await real(db, inputs, **kwargs)

    monkeypatch.setattr(answer, "prepare_call", held_first)
    first = asyncio.create_task(answer_call(client))
    await held.wait()
    second = await asyncio.wait_for(answer_call(client, OTHER_UUID), timeout=1.0)
    assert STREAM.search(second.text) and not first.done()
    release.set()
    assert STREAM.search((await first).text)
    assert sorted(row.status for row in await call_rows(rw_engine, tenant)) == ["answering", "answering"]
    assert [slot[1:] for slot in slots(pg)] == [("local", None), ("local", None)]


async def test_unreachable_database_returns_503_within_half_a_second(deps):
    async def accept_and_stay_silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(10)

    server = await asyncio.start_server(accept_and_stay_silent, "127.0.0.1", 0)
    silent = create_engine(f"postgresql://app_rw:unused@127.0.0.1:{server.sockets[0].getsockname()[1]}/kahiye")
    async with engine_client(replace(deps, db=silent)) as client:
        started = time.monotonic()
        with capture_logs() as logs:
            response = await answer_call(client)
        elapsed = time.monotonic() - started
    assert (response.status_code, response.content) == (503, b"")
    assert elapsed < 0.5
    assert [(log["event"], log["log_level"]) for log in logs] == [("db_unreachable_answer", "error")]
    await silent.dispose()
    server.close()


@pytest.mark.parametrize("failure", ["slow", "refused"])
async def test_prepare_over_the_cap_returns_503_and_leaves_the_row_routing(
    monkeypatch, pg, rw_engine, client, tenant, ready, failure
):
    async def failing_prepare(db, inputs, **kwargs):
        if failure == "refused":
            raise PrepareRefused(f"tenant {inputs.tenant_id} has no published default agent")
        await asyncio.sleep(5)

    monkeypatch.setattr(answer, "prepare_call", failing_prepare)
    monkeypatch.setattr(answer, "PREPARE_CAP_S", 0.2)
    with capture_logs() as logs:
        response = await answer_call(client)
    assert (response.status_code, response.content) == (503, b"")
    assert [(log["event"], log["log_level"]) for log in logs] == [("answer_unavailable", "error")]
    [row] = await call_rows(rw_engine, tenant)
    assert (row.status, row.engine_replica, row.answered_at) == ("routing", "local", None)
    assert slots(pg) == [(row.id, "local", None)]


async def test_hangup_during_prepare_makes_the_answer_hang_up(monkeypatch, pg, rw_engine, deps, client, tenant, ready):
    real = answer.prepare_call

    async def hung_up_meanwhile(db, inputs, **kwargs):
        prepared = await real(db, inputs, **kwargs)
        await finish_call(
            db,
            deps.jobs,
            tenant_id=inputs.tenant_id,
            call_id=inputs.call_id,
            ended_reason="callee_hangup",
            slot_reason="unclaimed",
            source="hangup_webhook",
        )
        return prepared

    monkeypatch.setattr(answer, "prepare_call", hung_up_meanwhile)
    assert (await answer_call(client)).text == HANGUP
    [row] = await call_rows(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.answered_at, row.routing_trace) == ("ended", "callee_hangup", None, None)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert (await conn.execute(select(CallSnapshot))).all() == []
    assert slots(pg) == [(row.id, "local", "unclaimed")]


async def test_answer_records_answer_webhook_ms_under_1800(rw_engine, client, tenant, ready):
    assert answer.PREPARE_CAP_S == 1.8
    await answer_call(client)
    [row] = await call_rows(rw_engine, tenant)
    ms = row.latency["answer_webhook_ms"]
    assert isinstance(ms, int) and 0 < ms <= 1800
    assert row.latency == {"answer_webhook_ms": ms}


async def test_anonymous_caller_is_answered_with_a_null_from(rw_engine, client, tenant, ready):
    form = answer_form(CALL_UUID) | {"From": "anonymous", "CallerName": "anonymous"}
    assert STREAM.search((await post_signed(client, "/plivo/answer", form)).text)
    [row] = await call_rows(rw_engine, tenant)
    assert (row.status, row.from_e164, row.to_e164) == ("answering", None, "+919000000001")


async def test_conflicting_insert_releases_the_losing_slot(monkeypatch, pg, rw_engine, client, tenant, ready):
    real = answer.reserve_slot

    async def racing(conn, call_id, tenant_id, direction):
        await insert_call(rw_engine, tenant_id, direction="inbound", status="routing", carrier_call_id=CALL_UUID)
        return await real(conn, call_id, tenant_id, direction)

    monkeypatch.setattr(answer, "reserve_slot", racing)
    response = await answer_call(client)
    assert (response.status_code, response.content) == (503, b"")
    [row] = await call_rows(rw_engine, tenant)
    assert (row.status, row.engine_replica) == ("routing", None)
    [(loser, replica, reason)] = slots(pg)
    assert (loser != row.id, replica, reason) == (True, "local", "leak")


MEDIA_BASE = "https://media.example.test"
PLAYED = re.compile(r"<Play>https://media\.example\.test/plivo/media/(v1\.[\w.-]+)</Play>")


async def set_fallback_locale(pg, tenant: SeededTenant) -> None:
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute(
            'update app.tenants set settings = settings || \'{"fallback_locale": "hi-IN"}\'::jsonb where id = %s',
            (tenant.tenant_id,),
        )


async def test_busy_answer_plays_the_wav_through_the_media_route_in_dev(pg, rw_engine, minio):
    settings = engine_settings(pg, minio, carrier_media_base_url=MEDIA_BASE)
    storage = ensure_bucket(settings, "fallback")
    tenant = await seed_inbound_tenant(rw_engine, KMS, status="suspended")
    await set_fallback_locale(pg, tenant)
    storage.put("fallback", busy_wav_key(tenant.tenant_id, "hi-IN"), b"RIFF-busy", content_type="audio/wav")
    async with engine_deps(settings) as deps, engine_client(deps) as client:
        response = await answer_call(client)
        [token] = PLAYED.findall(response.text)
        assert response.text == BUSY.replace("<Response>", f"<Response><Play>{MEDIA_BASE}/plivo/media/{token}</Play>")
        [row] = await call_rows(rw_engine, tenant)
        claims = verify_token(deps.settings, token, purpose="play", now=time.time())
        assert (claims.call_id, claims.tenant_id) == (row.id, tenant.tenant_id)
        assert 295 <= claims.exp - time.time() <= 300
        media = await client.get(f"/plivo/media/{token}")
        assert (media.status_code, media.headers["content-type"], media.content) == (200, "audio/wav", b"RIFF-busy")
        replayed = await answer_call(client)
        assert PLAYED.search(replayed.text)


async def test_media_route_needs_a_play_token(pg, rw_engine, minio):
    settings = engine_settings(pg, minio, carrier_media_base_url=MEDIA_BASE)
    ensure_bucket(settings, "fallback")
    tenant = await seed_inbound_tenant(rw_engine, KMS)
    ids = {"call_id": new_id(), "tenant_id": tenant.tenant_id}
    async with engine_deps(settings) as deps, engine_client(deps) as client:
        now = time.time()
        media = mint_token(settings, purpose="media", ttl_s=60, now=now, **ids)
        expired = mint_token(settings, purpose="play", ttl_s=300, now=now - 301, **ids)
        play = mint_token(settings, purpose="play", ttl_s=300, now=now, **ids)
        assert (await client.get("/plivo/media/garbage")).status_code == 403
        assert (await client.get(f"/plivo/media/{media}")).status_code == 403
        assert (await client.get(f"/plivo/media/{expired}")).status_code == 410
        assert (await client.get(f"/plivo/media/{play}")).status_code == 404
        await set_fallback_locale(pg, tenant)
        assert (await client.get(f"/plivo/media/{play}")).status_code == 404


async def test_media_route_is_absent_without_carrier_media_base(pg, deps, client, tenant):
    play = mint_token(
        deps.settings, purpose="play", ttl_s=300, now=time.time(), call_id=new_id(), tenant_id=tenant.tenant_id
    )
    assert (await client.get(f"/plivo/media/{play}")).status_code == 404
    assert "/plivo/media/{token}" not in {getattr(route, "path", "") for route in create_app(deps.settings).routes}


async def test_answer_webhook_writes_contact_id(rw_engine, client, tenant, ready):
    await gate_on(rw_engine, tenant.tenant_id)
    assert STREAM.search((await answer_call(client)).text)
    [row] = await call_rows(rw_engine, tenant)
    [placeholder] = await contacts(rw_engine, tenant.tenant_id)
    assert (row.contact_id, placeholder.source, placeholder.phone_e164) == (placeholder.id, "unknown", "+919000000002")
    assert row.routing_trace["lookup"]["outcome"] == "not_configured"
    assert set(row.latency) == {"answer_webhook_ms"}


async def test_answer_records_the_lookup_and_its_latency(rw_engine, deps, tenant, ready):
    await gate_on(rw_engine, tenant.tenant_id)
    await configure_lookup(rw_engine, tenant.tenant_id, deps.kms)
    match = {"found": True, "contact": {"external_id": "L1", "name": "Lookup Person"}}
    with respx.mock() as mock:
        mock.post(PINNED_URL).respond(200, json=match)
        async with engine_client(replace(deps, lookup=lookup_client(deps.http, deps.kms))) as client:
            assert STREAM.search((await answer_call(client)).text)
    [row] = await call_rows(rw_engine, tenant)
    [contact] = await contacts(rw_engine, tenant.tenant_id)
    assert (row.contact_id, contact.external_id, contact.source) == (contact.id, "L1", "lookup")
    assert row.routing_trace["lookup"]["outcome"] == "matched"
    assert row.latency["lookup_ms"] == row.routing_trace["lookup"]["latency_ms"]
    assert isinstance(row.latency["lookup_ms"], int)
