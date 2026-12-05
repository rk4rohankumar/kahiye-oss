import re
from datetime import timedelta
from typing import Any, LiteralString
from uuid import UUID

import httpx
import psycopg
import pytest
from engine_harness import (
    CALL_UUID,
    FIXED_NOW,
    REQUEST_UUID,
    STREAM_ID,
    STREAM_URL,
    VOICE_BASE,
    SeededTenant,
    engine_client,
    engine_deps,
    engine_settings,
    outbound_dialing,
    post_signed,
    seed_outbound_tenant,
)
from factories import heartbeat
from plivo_forms import outbound_answer_form, sign_post
from psycopg.rows import dict_row
from syrupy.assertion import SnapshotAssertion

from kahiye.core.kms import LocalKms
from kahiye.core.tokens import mint_token, verify_token
from kahiye.engine.socket import claim_media
from kahiye.telephony.base import StreamStart

KMS = LocalKms(bytes(range(32)))
HANGUP = '<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>'
TOKEN = re.compile(r"v1\.[\w-]{51}\.[\w-]{22}")
ROW = (
    "select status, carrier_call_id, carrier_request_id, answered_at, engine_replica, latency"
    " from app.calls where id = %s"
)


@pytest.fixture
async def deps(pg):
    async with engine_deps(engine_settings(pg, replica_id="h1a")) as deps:
        deps.clock = lambda: FIXED_NOW
        yield deps


@pytest.fixture
async def client(deps):
    async with engine_client(deps) as client:
        yield client


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    await heartbeat(rw_engine, "h2a", cap=6)
    return await seed_outbound_tenant(rw_engine, KMS)


def row(pg, call_id: UUID) -> dict[str, Any]:
    with psycopg.connect(pg.superuser_dsn) as conn, conn.cursor(row_factory=dict_row) as cursor:
        found = cursor.execute(ROW, (call_id,)).fetchone()
    assert found is not None
    return found


def open_slots(pg, call_id: UUID) -> list[str]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        query = "select replica_id from app.engine_slots where call_id = %s and released_at is null"
        return [replica for (replica,) in conn.execute(query, (call_id,)).fetchall()]


def superuser(pg, query: LiteralString, *params: Any) -> None:
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute(query, params)


async def answer(client: httpx.AsyncClient, path: str, **form: Any) -> httpx.Response:
    return await post_signed(client, path, outbound_answer_form(CALL_UUID, **form))


async def test_outbound_answer_binds_and_streams_to_the_slot_replica(
    pg, deps, client, tenant, snapshot: SnapshotAssertion
):
    call_id, path = await outbound_dialing(deps, tenant)
    await heartbeat(deps.db, "h1a", cap=6)
    response = await answer(client, path, request_uuid=REQUEST_UUID)
    assert (response.status_code, response.headers["content-type"]) == (200, "application/xml")
    assert TOKEN.sub("v1.TOKEN.MAC", response.text) == snapshot(name="outbound_stream.xml")
    match = STREAM_URL.search(response.text)
    assert match is not None and match[1].startswith("wss://voice.example.test/ws/plivo/h2a/")
    claims = verify_token(deps.settings, match[1].rsplit("/", 1)[1], purpose="media", now=FIXED_NOW.timestamp())
    assert (claims.call_id, claims.tenant_id) == (call_id, tenant.tenant_id)
    found = row(pg, call_id)
    assert (found["status"], found["carrier_call_id"], found["carrier_request_id"]) == (
        "answering",
        CALL_UUID,
        REQUEST_UUID,
    )
    assert (found["answered_at"], found["engine_replica"]) == (FIXED_NOW, "h2a")
    assert 0 <= found["latency"]["answer_webhook_ms"] <= 1800
    assert open_slots(pg, call_id) == ["h2a"]


async def test_outbound_answer_replay_hangs_up(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    assert "<Stream " in (await answer(client, path)).text
    bound = row(pg, call_id)
    deps.clock = lambda: FIXED_NOW + timedelta(seconds=5)
    replayed = await answer(client, path)
    assert (replayed.status_code, replayed.text) == (200, HANGUP)
    assert row(pg, call_id) == bound


@pytest.mark.parametrize("status", ["failed", "not_connected", "queued", "ended"])
async def test_outbound_answer_for_a_resolved_row_hangs_up(pg, deps, client, tenant, status):
    call_id, path = await outbound_dialing(deps, tenant)
    superuser(pg, "update app.calls set status = %s where id = %s", status, call_id)
    response = await answer(client, path)
    assert (response.status_code, response.text) == (200, HANGUP)
    found = row(pg, call_id)
    assert (found["status"], found["carrier_call_id"], found["answered_at"]) == (status, None, None)


async def test_outbound_answer_resolves_dialing_unknown(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    superuser(pg, "update app.calls set status = 'dialing_unknown', carrier_request_id = null where id = %s", call_id)
    assert "<Stream " in (await answer(client, path, request_uuid=REQUEST_UUID)).text
    found = row(pg, call_id)
    assert (found["status"], found["carrier_call_id"], found["carrier_request_id"]) == (
        "answering",
        CALL_UUID,
        REQUEST_UUID,
    )


async def test_outbound_answer_reserves_again_when_the_slot_was_released(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    superuser(pg, "select platform.release_engine_slot(%s, 'replica_restart')", call_id)
    await heartbeat(deps.db, "h2a", state="draining", cap=6)
    await heartbeat(deps.db, "h1a", cap=6)
    match = STREAM_URL.search((await answer(client, path)).text)
    assert match is not None and "/ws/plivo/h1a/" in match[1]
    assert (row(pg, call_id)["engine_replica"], open_slots(pg, call_id)) == ("h1a", ["h1a"])


async def test_outbound_answer_without_capacity_hangs_up_and_leaves_the_row(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    superuser(pg, "select platform.release_engine_slot(%s, 'replica_restart')", call_id)
    await heartbeat(deps.db, "h2a", state="draining", cap=6)
    before = row(pg, call_id)
    assert (await answer(client, path)).text == HANGUP
    assert (row(pg, call_id), open_slots(pg, call_id)) == (before, [])
    assert before["status"] == "dialing"


async def test_outbound_answer_token_and_signature_checks(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    before = row(pg, call_id)
    media = mint_token(
        deps.settings, call_id=call_id, tenant_id=tenant.tenant_id, purpose="media", ttl_s=60, now=FIXED_NOW.timestamp()
    )
    form = outbound_answer_form(CALL_UUID)
    responses = [
        await answer(client, "/plivo/answer/outbound/v1.not-a-token"),
        await answer(client, f"/plivo/answer/outbound/{media}"),
        await client.post(path, data=form, headers=sign_post(VOICE_BASE + path, form, token="rotated-token")),
        await client.post(path, data=form, headers={}),
    ]
    assert [(r.status_code, r.content) for r in responses] == [(403, b"")] * 4
    deps.clock = lambda: FIXED_NOW + timedelta(seconds=1590)
    assert (await answer(client, path)).status_code == 410
    assert row(pg, call_id) == before


async def test_media_claim_works_on_an_outbound_binding(pg, deps, client, tenant):
    call_id, path = await outbound_dialing(deps, tenant)
    match = STREAM_URL.search((await answer(client, path)).text)
    assert match is not None
    claims = verify_token(deps.settings, match[1].rsplit("/", 1)[1], purpose="media", now=FIXED_NOW.timestamp())
    deps.settings = deps.settings.model_copy(update={"replica_id": "h2a"})
    start = StreamStart(CALL_UUID, STREAM_ID, "00000000", "audio/x-mulaw", 8000)
    claimed = await claim_media(deps, claims, start)
    assert claimed is not None and claimed.call_id == call_id
    assert row(pg, call_id)["status"] == "in_progress"
