import asyncio
import json
import time
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
import structlog
from engine_harness import (
    VOICE_BASE,
    SeededTenant,
    answered_call,
    engine_client,
    engine_deps,
    engine_settings,
    fake_call,
    outbound_fake_call,
    post_signed,
    seed_inbound_tenant,
    seed_outbound_tenant,
)
from factories import heartbeat
from golden import golden_events
from live_server import serve, socket_app
from plivo_forms import hangup_form, sign_upgrade
from sqlalchemy import select, update
from structlog.testing import capture_logs
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

import kahiye.engine.socket as socket_module
from kahiye.contracts import CompiledCall
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call
from kahiye.core.tokens import callback_ttl_s, mint_token
from kahiye.engine.fakes import FakeScript
from kahiye.engine.media import PlivoMedia
from kahiye.engine.socket import POLICY_VIOLATION, SIGNED_SCHEMES, START_TIMEOUT_S, WS_SIGNED_SCHEME, ClaimedCall

KMS = LocalKms(bytes(range(32)))
CALL_UUID = "00000000-0000-4000-8000-000000000001"
STREAM_ID = "11111111-1111-4111-8111-111111111101"
UPGRADE_HOST = "voice.example.test"


class Runs:
    def __init__(self) -> None:
        self.calls: list[tuple[PlivoMedia, ClaimedCall, dict[str, Any]]] = []

    async def __call__(self, deps: Any, media: PlivoMedia, call: ClaimedCall) -> None:
        self.calls.append((media, call, structlog.contextvars.get_contextvars()))
        await media.websocket.close()


@pytest.fixture
async def deps(pg):
    async with engine_deps(engine_settings(pg)) as deps:
        deps.replica.state = "ready"
        yield deps


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    await heartbeat(rw_engine, "local", cap=6)
    return await seed_inbound_tenant(rw_engine, KMS)


@pytest.fixture
def runs() -> Runs:
    return Runs()


@pytest.fixture
async def port(deps, runs):
    async with serve(socket_app(deps, runs)) as port:
        yield port


def start_message(call_uuid: str = CALL_UUID) -> str:
    message = json.loads(golden_events("ws_start")[0]["raw"])
    message["start"] |= {"callId": call_uuid, "streamId": STREAM_ID}
    return json.dumps(message)


def path_of(url: str) -> str:
    return url.removeprefix("wss://voice.example.test")


def upgrade(port: int, path: str, *, scheme: str = WS_SIGNED_SCHEME, token: str = "plivo-test-token") -> connect:
    headers = sign_upgrade(f"{scheme}://{UPGRADE_HOST}{path}", token=token)
    return connect(f"ws://127.0.0.1:{port}{path}", additional_headers=headers, open_timeout=5)


async def closed_with(socket: ClientConnection) -> int | None:
    with pytest.raises(ConnectionClosed):
        async with asyncio.timeout(5):
            while True:
                await socket.recv()
    return socket.close_code


async def refused(port: int, path: str, **kwargs: Any) -> int:
    with pytest.raises(InvalidStatus) as refusal:
        async with upgrade(port, path, **kwargs):
            pass
    return refusal.value.response.status_code


async def the_call(engine, tenant: SeededTenant) -> Any:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        return (await conn.execute(select(Call).where(Call.carrier_call_id == CALL_UUID))).one()


async def test_valid_upgrade_claims_the_call_and_runs_it(rw_engine, deps, tenant, runs, port):
    url, claims = await answered_call(deps, call_uuid=CALL_UUID)
    assert VOICE_BASE == f"https://{UPGRADE_HOST}" and SIGNED_SCHEMES == ("https", "wss", "http", "ws")
    assert WS_SIGNED_SCHEME == "http" and START_TIMEOUT_S == 5.0
    async with upgrade(port, path_of(url)) as socket:
        await socket.send(start_message())
        assert await closed_with(socket) == 1000
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.recording_status) == ("in_progress", "recording")
    assert row.media_started_at is not None and row.heartbeat_at is not None
    [(media, call, context)] = runs.calls
    assert type(media) is PlivoMedia and media.start.stream_id == STREAM_ID
    assert (call.call_id, call.tenant_id, call.carrier_call_id) == (claims.call_id, tenant.tenant_id, CALL_UUID)
    assert isinstance(call.compiled, CompiledCall) and call.compiled.call.id == claims.call_id
    assert (call.media_started_at, call.answered_at) == (row.media_started_at, row.answered_at)
    assert call.answer_webhook_ms == row.latency["answer_webhook_ms"]
    assert call.creds.carrier_account_id == tenant.carrier_account_id
    assert context == {
        "tenant_id": str(tenant.tenant_id),
        "call_id": str(claims.call_id),
        "carrier_call_id": CALL_UUID,
        "agent_version_id": str(tenant.agent_version_id),
        "replica": "local",
    }


async def test_socket_for_another_replica_is_refused_before_accept(rw_engine, deps, tenant, runs, port):
    url, _ = await answered_call(deps, call_uuid=CALL_UUID)
    with capture_logs() as logs:
        assert await refused(port, path_of(url).replace("/local/", "/h2a/")) == 403
    assert [log["event"] for log in logs] == ["ws_wrong_replica"]
    assert (await the_call(rw_engine, tenant)).status == "answering" and runs.calls == []


async def test_upgrade_with_a_bad_signature_is_refused_before_accept(rw_engine, deps, tenant, runs, port):
    url, _ = await answered_call(deps, call_uuid=CALL_UUID)
    path = path_of(url)
    others = [scheme for scheme in SIGNED_SCHEMES if scheme != WS_SIGNED_SCHEME]
    with capture_logs() as logs:
        assert await refused(port, path, token="rotated-token") == 403
        for scheme in others:
            assert await refused(port, path, scheme=scheme) == 403
    assert [(log["event"], log["matches"]) for log in logs] == [
        ("ws_signature_invalid", []),
        *[("ws_signature_invalid", [scheme]) for scheme in others],
    ]
    assert "rotated-token" not in json.dumps(logs, default=str)
    assert (await the_call(rw_engine, tenant)).status == "answering" and runs.calls == []


async def test_socket_is_refused_while_the_replica_is_starting(rw_engine, deps, tenant, runs, port):
    url, _ = await answered_call(deps, call_uuid=CALL_UUID)
    deps.replica.state = "starting"
    with capture_logs() as logs:
        assert await refused(port, path_of(url)) == 403
    assert [(log["event"], log["state"]) for log in logs] == [("ws_replica_not_ready", "starting")]
    assert (await the_call(rw_engine, tenant)).status == "answering" and runs.calls == []


async def test_expired_or_wrong_purpose_token_is_refused_before_accept(rw_engine, deps, tenant, runs, pg):
    url, claims = await answered_call(deps, call_uuid=CALL_UUID)
    late = replace(deps, clock=lambda: deps.clock() + timedelta(seconds=61))
    callback = mint_token(
        deps.settings,
        call_id=claims.call_id,
        tenant_id=claims.tenant_id,
        purpose="callback",
        ttl_s=callback_ttl_s(600),
        now=time.time(),
    )
    with capture_logs() as logs:
        async with serve(socket_app(late, runs)) as port:
            assert await refused(port, path_of(url)) == 403
        async with serve(socket_app(deps, runs)) as port:
            assert await refused(port, f"/ws/plivo/local/{callback}") == 403
    assert [(log["event"], log["error"]) for log in logs] == [
        ("ws_token_refused", "TokenExpired"),
        ("ws_token_refused", "TokenInvalid"),
    ]
    assert (await the_call(rw_engine, tenant)).status == "answering" and runs.calls == []


async def test_start_for_another_call_closes_1008(rw_engine, deps, tenant, runs, port):
    url, _ = await answered_call(deps, call_uuid=CALL_UUID)
    async with upgrade(port, path_of(url)) as socket:
        await socket.send(start_message("00000000-0000-4000-8000-000000000009"))
        assert await closed_with(socket) == POLICY_VIOLATION == 1008
    assert (await the_call(rw_engine, tenant)).status == "answering" and runs.calls == []


async def test_replayed_socket_closes_1008(rw_engine, deps, tenant, runs, port):
    url, _ = await answered_call(deps, call_uuid=CALL_UUID)
    for expected in (1000, 1008):
        async with upgrade(port, path_of(url)) as socket:
            await socket.send(start_message())
            assert await closed_with(socket) == expected
    assert len(runs.calls) == 1


async def test_call_whose_slot_is_on_another_replica_closes_1008(rw_engine, deps, tenant, runs, port):
    url, claims = await answered_call(deps, call_uuid=CALL_UUID)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(update(Call).where(Call.id == claims.call_id).values(engine_replica="h2a"))
    async with upgrade(port, path_of(url)) as socket:
        await socket.send(start_message())
        assert await closed_with(socket) == 1008
    assert (await the_call(rw_engine, tenant)).status == "answering" and runs.calls == []


async def test_socket_after_a_hangup_closes_1008(rw_engine, deps, tenant, runs, port):
    url, _ = await answered_call(deps, call_uuid=CALL_UUID)
    async with engine_client(deps) as client:
        assert (await post_signed(client, "/plivo/hangup", hangup_form(CALL_UUID))).status_code == 200
    async with upgrade(port, path_of(url)) as socket:
        await socket.send(start_message())
        assert await closed_with(socket) == 1008
    row = await the_call(rw_engine, tenant)
    assert (row.status, row.ended_reason, row.media_started_at) == ("ended", "callee_hangup", None)
    assert runs.calls == []


async def test_missing_start_event_closes_after_the_timeout(monkeypatch, rw_engine, deps, tenant, runs, port):
    monkeypatch.setattr(socket_module, "START_TIMEOUT_S", 0.3)
    url, _ = await answered_call(deps, call_uuid=CALL_UUID)
    began = time.monotonic()
    with capture_logs() as logs:
        async with upgrade(port, path_of(url)) as socket:
            assert await closed_with(socket) == 1008
    assert 0.3 <= time.monotonic() - began < 2
    assert [log["event"] for log in logs] == ["ws_start_refused"]
    assert (await the_call(rw_engine, tenant)).status == "answering" and runs.calls == []


@pytest.mark.parametrize(
    ("direction", "did", "caller"),
    [("inbound", "+919000000001", "+919000000002"), ("outbound", "+919000000001", "+919000000002")],
)
async def test_claimed_call_carries_did_and_caller(rw_engine, deps, direction, did, caller):
    await heartbeat(rw_engine, "local", cap=6)
    if direction == "inbound":
        await seed_inbound_tenant(rw_engine, KMS)
        _, call = await fake_call(deps, FakeScript())
    else:
        _, call = await outbound_fake_call(deps, await seed_outbound_tenant(rw_engine, KMS), FakeScript())
    assert (call.compiled.call.direction, call.did_e164, call.caller_e164) == (direction, did, caller)
