import asyncio
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import structlog
from engine_harness import answered_call, engine_client, engine_deps, engine_settings, seed_inbound_tenant
from factories import heartbeat
from fake_browser.browser_sim import make_offer
from sqlalchemy import select
from structlog.testing import capture_logs

from kahiye.contracts import TestCallCreate
from kahiye.core.audit import Actor
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call
from kahiye.core.tokens import TEST_TTL_S, mint_token
from kahiye.engine import session, webrtc
from kahiye.engine.media import WebRTCMedia, WebRTCPeers
from kahiye.engine.socket import ClaimedCall
from kahiye.tenants.browser_calls import start_browser_call
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings

APP_ORIGIN = "http://localhost:3000"


class Runs:
    """A run_call stand-in that holds the call open until released, so its peer stays bound."""

    def __init__(self) -> None:
        self.calls: list[tuple[WebRTCMedia, ClaimedCall, dict[str, Any]]] = []
        self.release = asyncio.Event()
        self.started = asyncio.Event()

    async def __call__(self, deps: Any, media: WebRTCMedia, call: ClaimedCall) -> None:
        self.calls.append((media, call, structlog.contextvars.get_contextvars()))
        self.started.set()
        await self.release.wait()


@pytest.fixture
async def deps(pg):
    async with engine_deps(engine_settings(pg, webrtc_ice_servers="none")) as deps:
        deps.replica.state = "ready"
        yield deps


@pytest.fixture
async def runs(deps, monkeypatch) -> AsyncIterator[Runs]:
    runs = Runs()
    monkeypatch.setattr(session, "run_call", runs)
    yield runs
    runs.release.set()
    await asyncio.gather(*deps.background, return_exceptions=True)


@pytest.fixture
async def client(deps, runs) -> AsyncIterator[httpx.AsyncClient]:
    async with engine_client(deps) as client:
        yield client


async def web_tenant(engine) -> TenantIds:
    await heartbeat(engine, "local", cap=6)
    return await create_tenant(
        engine,
        slug=f"t{uuid4().hex[:10]}",
        legal_name="Demo",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(),
    )


async def web_call(engine, deps, ids: TenantIds, requester: Actor | None = None) -> tuple[UUID, str]:
    started = await start_browser_call(
        engine,
        deps.settings,
        tenant_id=ids.tenant_id,
        requester=requester or Actor("user", uuid4()),
        body=TestCallCreate.model_validate({"agent_id": ids.agent_id}),
        now=deps.clock(),
    )
    return started.call_id, started.offer_url.rsplit("token=", 1)[1]


async def row(engine, tenant_id: UUID, call_id: UUID) -> Any:
    async with tenant_tx(engine, tenant_id) as conn:
        return (await conn.execute(select(Call).where(Call.id == call_id))).one()


async def offer(client: httpx.AsyncClient, token: str, body: dict[str, Any], *, replica: str = "local"):
    return await client.post(f"/webrtc/{replica}/offer", params={"token": token}, json=body)


async def fresh_offer() -> dict[str, Any]:
    return (await make_offer()).model_dump(exclude_none=True)


def refused(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["code"] == code
    assert response.json()["message"]


async def test_offer_on_another_replica_is_403(rw_engine, deps, client):
    ids = await web_tenant(rw_engine)
    call_id, token = await web_call(rw_engine, deps, ids)
    refused(await offer(client, token, await fresh_offer(), replica="h9z"), 403, "wrong_replica")
    assert (await row(rw_engine, ids.tenant_id, call_id)).status == "answering"


async def test_offer_before_ready_is_403(rw_engine, deps, client):
    ids = await web_tenant(rw_engine)
    call_id, token = await web_call(rw_engine, deps, ids)
    deps.replica.state = "starting"
    refused(await offer(client, token, await fresh_offer()), 403, "replica_not_ready")
    assert (await row(rw_engine, ids.tenant_id, call_id)).status == "answering"


async def test_media_token_is_not_a_test_token(rw_engine, deps, client):
    ids = await web_tenant(rw_engine)
    call_id, _ = await web_call(rw_engine, deps, ids)
    media = mint_token(
        deps.settings, call_id=call_id, tenant_id=ids.tenant_id, purpose="media", ttl_s=300, now=time.time()
    )
    refused(await offer(client, media, await fresh_offer()), 403, "token_invalid")
    refused(await offer(client, "v1.garbage", await fresh_offer()), 403, "token_invalid")


async def test_expired_test_token_is_410(rw_engine, deps, client):
    ids = await web_tenant(rw_engine)
    call_id, token = await web_call(rw_engine, deps, ids)
    later = deps.clock() + timedelta(seconds=301)
    deps.clock = lambda: later
    refused(await offer(client, token, await fresh_offer()), 410, "token_expired")
    assert (await row(rw_engine, ids.tenant_id, call_id)).status == "answering"


async def test_offer_claims_once(rw_engine, deps, client, runs):
    ids = await web_tenant(rw_engine)
    call_id, token = await web_call(rw_engine, deps, ids)
    offered_at = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=1)
    deps.clock = lambda: offered_at
    with capture_logs() as logs:
        first = await offer(client, token, await fresh_offer())
    assert first.status_code == 200, first.text
    answer = first.json()
    assert answer["type"] == "answer" and answer["sdp"].startswith("v=0") and answer["pc_id"]
    assert deps.peers.call_of(answer["pc_id"]) == call_id
    claimed_row = await row(rw_engine, ids.tenant_id, call_id)
    assert claimed_row.status == "in_progress" and claimed_row.media_started_at is not None
    assert claimed_row.answered_at == offered_at
    assert claimed_row.latency["webrtc_answer_ms"] >= 0
    answered = [log for log in logs if log["event"] == "webrtc_offer_answered"]
    assert len(answered) == 1 and answered[0]["answer_ms"] == claimed_row.latency["webrtc_answer_ms"]
    assert token not in str(logs)
    await asyncio.wait_for(runs.started.wait(), 5)
    media, claimed, context = runs.calls[0]
    assert isinstance(media, WebRTCMedia) and media.connection.pc_id == answer["pc_id"] and media.narrowband is True
    assert claimed.call_id == call_id and claimed.answered_at == offered_at
    assert (claimed.creds, claimed.carrier_call_id, claimed.start, claimed.answer_webhook_ms) == (None, None, None, 0)
    assert context == {"tenant_id": str(ids.tenant_id), "call_id": str(call_id), "replica": "local", "direction": "web"}
    refused(await offer(client, token, await fresh_offer()), 409, "already_claimed")
    assert len(deps.peers) == 1
    again = await offer(client, token, await fresh_offer() | {"pc_id": answer["pc_id"]})
    assert again.status_code == 200, again.text
    assert again.json()["pc_id"] == answer["pc_id"] and len(runs.calls) == 1


async def test_peer_is_closed_when_the_call_ends(rw_engine, deps, client, runs):
    ids = await web_tenant(rw_engine)
    _, token = await web_call(rw_engine, deps, ids)
    first = await offer(client, token, await fresh_offer())
    assert first.status_code == 200 and len(deps.peers) == 1
    runs.release.set()
    await asyncio.wait_for(asyncio.gather(*deps.background), 5)
    assert len(deps.peers) == 0 and not deps.background


async def test_offer_for_a_phone_call_row_is_refused(rw_engine, deps, client):
    tenant = await seed_inbound_tenant(rw_engine, LocalKms(bytes(range(32))))
    await heartbeat(rw_engine, "local", cap=6)
    _, claims = await answered_call(deps, call_uuid="00000000-0000-4000-8000-0000000000a8")
    token = mint_token(
        deps.settings, call_id=claims.call_id, tenant_id=claims.tenant_id, purpose="test", ttl_s=300, now=time.time()
    )
    refused(await offer(client, token, await fresh_offer()), 409, "already_claimed")
    assert (await row(rw_engine, tenant.tenant_id, claims.call_id)).status == "answering"
    assert len(deps.peers) == 0


@pytest.mark.parametrize(
    "sdp", ["x", "v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 0\r\n"]
)
async def test_garbage_sdp_is_422_and_claims_nothing(rw_engine, deps, client, sdp):
    ids = await web_tenant(rw_engine)
    call_id, token = await web_call(rw_engine, deps, ids)
    refused(await offer(client, token, {"sdp": sdp, "type": "offer"}), 422, "validation_failed")
    refused(await offer(client, token, {"sdp": "v=0", "type": "answer"}), 422, "validation_failed")
    assert (await row(rw_engine, ids.tenant_id, call_id)).status == "answering"
    assert len(deps.peers) == 0
    assert (await offer(client, token, await fresh_offer())).status_code == 200


async def test_full_replica_is_503_and_claims_nothing(rw_engine, deps, client):
    ids = await web_tenant(rw_engine)
    call_id, token = await web_call(rw_engine, deps, ids)
    deps.peers = WebRTCPeers(limit=0)
    response = await offer(client, token, await fresh_offer())
    refused(response, 503, "capacity")
    assert response.headers["retry-after"] == "5"
    assert (await row(rw_engine, ids.tenant_id, call_id)).status == "answering"


async def test_patch_for_a_foreign_pc_is_404(rw_engine, deps, client):
    ids = await web_tenant(rw_engine)
    _, token_a = await web_call(rw_engine, deps, ids)
    _, token_b = await web_call(rw_engine, deps, ids)
    pc_a = (await offer(client, token_a, await fresh_offer())).json()["pc_id"]
    pc_b = (await offer(client, token_b, await fresh_offer())).json()["pc_id"]
    patch = {"pc_id": pc_a, "candidates": [{"candidate": "", "sdp_mid": "0", "sdp_mline_index": 0}]}
    response = await client.patch("/webrtc/local/offer", params={"token": token_b}, json=patch)
    refused(response, 404, "peer_not_found")
    renegotiate = await offer(client, token_b, await fresh_offer() | {"pc_id": pc_a})
    refused(renegotiate, 404, "peer_not_found")
    own = await client.patch("/webrtc/local/offer", params={"token": token_b}, json=patch | {"pc_id": pc_b})
    assert own.status_code == 204, own.text
    later = deps.clock() + timedelta(seconds=301)
    deps.clock = lambda: later
    foreign = await client.patch("/webrtc/local/offer", params={"token": token_b}, json=patch | {"pc_id": pc_a})
    refused(foreign, 410, "token_expired")


async def test_an_expired_token_still_recovers_its_bound_peer(rw_engine, deps, client):
    ids = await web_tenant(rw_engine)
    _, token = await web_call(rw_engine, deps, ids)
    _, unused = await web_call(rw_engine, deps, ids)
    pc_id = (await offer(client, token, await fresh_offer())).json()["pc_id"]
    later = deps.clock() + timedelta(seconds=TEST_TTL_S + 1)
    deps.clock = lambda: later
    patch = {"pc_id": pc_id, "candidates": [{"candidate": "", "sdp_mid": "0", "sdp_mline_index": 0}]}
    patched = await client.patch("/webrtc/local/offer", params={"token": token}, json=patch)
    assert patched.status_code == 204, patched.text
    restarted = await offer(client, token, await fresh_offer() | {"pc_id": pc_id, "restart_pc": True})
    assert restarted.status_code == 200, restarted.text
    new_pc = restarted.json()["pc_id"]
    assert deps.peers.call_of(new_pc) is not None
    refused(await offer(client, token, await fresh_offer() | {"pc_id": "unbound"}), 410, "token_expired")
    refused(await offer(client, token, await fresh_offer()), 410, "token_expired")
    refused(await offer(client, unused, await fresh_offer() | {"pc_id": new_pc}), 410, "token_expired")
    bad = await client.patch("/webrtc/local/offer", params={"token": "v1.garbage"}, json=patch | {"pc_id": new_pc})
    refused(bad, 403, "token_invalid")


async def test_a_failed_claim_closes_the_peer_and_is_503(rw_engine, deps, client, monkeypatch):
    ids = await web_tenant(rw_engine)
    call_id, token = await web_call(rw_engine, deps, ids)

    class Broken:
        @staticmethod
        def model_validate(value: object) -> None:
            raise RuntimeError("snapshot unreadable")

    monkeypatch.setattr(webrtc, "CompiledCall", Broken)
    response = await client.post(
        "/webrtc/local/offer", params={"token": token}, json=await fresh_offer(), headers={"Origin": APP_ORIGIN}
    )
    refused(response, 503, "claim_failed")
    assert response.headers["access-control-allow-origin"] == APP_ORIGIN
    claimed = await row(rw_engine, ids.tenant_id, call_id)
    assert (claimed.status, claimed.media_started_at) == ("answering", None)
    assert len(deps.peers) == 0


async def test_cors_origin_ignores_a_trailing_slash(pg):
    async with engine_deps(engine_settings(pg, webrtc_ice_servers="none", app_origin=APP_ORIGIN + "/")) as deps:
        async with engine_client(deps) as client:
            preflight = {"Access-Control-Request-Method": "POST", "Origin": APP_ORIGIN}
            allowed = await client.options("/webrtc/local/offer", headers=preflight)
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == APP_ORIGIN


async def test_malformed_candidate_is_422(rw_engine, deps, client):
    ids = await web_tenant(rw_engine)
    _, token = await web_call(rw_engine, deps, ids)
    pc_id = (await offer(client, token, await fresh_offer())).json()["pc_id"]
    bad = {"pc_id": pc_id, "candidates": [{"candidate": "candidate:1 1 udp", "sdp_mid": "0", "sdp_mline_index": 0}]}
    refused(await client.patch("/webrtc/local/offer", params={"token": token}, json=bad), 422, "validation_failed")
    refused(
        await client.patch("/webrtc/local/offer", params={"token": token}, json={"pc_id": 1}), 422, "validation_failed"
    )


async def test_preflight_allows_only_the_app_origin(deps, client):
    preflight = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"}
    allowed = await client.options("/webrtc/local/offer", headers=preflight | {"Origin": APP_ORIGIN})
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == APP_ORIGIN
    assert {"POST", "PATCH"} <= {m.strip() for m in allowed.headers["access-control-allow-methods"].split(",")}
    assert "access-control-allow-credentials" not in allowed.headers
    evil = await client.options("/webrtc/local/offer", headers=preflight | {"Origin": "https://evil.test"})
    assert "access-control-allow-origin" not in evil.headers
    simple = await client.post("/webrtc/local/offer", params={"token": "x"}, json={}, headers={"Origin": APP_ORIGIN})
    assert simple.headers["access-control-allow-origin"] == APP_ORIGIN


async def test_plivo_paths_send_no_cors_headers(deps, client):
    response = await client.post("/plivo/answer", data={}, headers={"Origin": APP_ORIGIN})
    assert "access-control-allow-origin" not in response.headers
    preflight = await client.options(
        "/plivo/answer", headers={"Origin": APP_ORIGIN, "Access-Control-Request-Method": "POST"}
    )
    assert "access-control-allow-origin" not in preflight.headers
    live = await client.get("/live", headers={"Origin": APP_ORIGIN})
    assert "access-control-allow-origin" not in live.headers


async def test_a_bad_token_is_refused_before_the_body_is_read(rw_engine, deps, client):
    garbage = {"token": "v1.garbage"}
    refused(await client.post("/webrtc/local/offer", params=garbage, content=b"{"), 403, "token_invalid")
    ids = await web_tenant(rw_engine)
    call_id, token = await web_call(rw_engine, deps, ids)
    huge = b'{"sdp": "' + b"x" * (64 * 1024) + b'", "type": "offer"}'
    refused(await client.post("/webrtc/local/offer", params=garbage, content=huge), 403, "token_invalid")
    refused(await client.post("/webrtc/local/offer", params={"token": token}, content=huge), 413, "body_too_large")
    patched = await client.patch("/webrtc/local/offer", params={"token": token}, content=huge)
    refused(patched, 413, "body_too_large")
    assert (await row(rw_engine, ids.tenant_id, call_id)).status == "answering"


async def test_a_claimed_call_opens_no_second_peer(rw_engine, deps, client, monkeypatch):
    ids = await web_tenant(rw_engine)
    _, token = await web_call(rw_engine, deps, ids)
    assert (await offer(client, token, await fresh_offer())).status_code == 200
    opened: list[object] = []
    real_open = deps.peers.open

    async def spy(*args: Any, **kwargs: Any) -> Any:
        opened.append(args)
        return await real_open(*args, **kwargs)

    monkeypatch.setattr(deps.peers, "open", spy)
    refused(await offer(client, token, await fresh_offer()), 409, "already_claimed")
    assert opened == [] and len(deps.peers) == 1


async def test_a_draining_replica_still_recovers_bound_peers(rw_engine, deps, client):
    ids = await web_tenant(rw_engine)
    _, token = await web_call(rw_engine, deps, ids)
    _, other = await web_call(rw_engine, deps, ids)
    pc_id = (await offer(client, token, await fresh_offer())).json()["pc_id"]
    deps.replica.state = "draining"
    patch = {"pc_id": pc_id, "candidates": [{"candidate": "", "sdp_mid": "0", "sdp_mline_index": 0}]}
    assert (await client.patch("/webrtc/local/offer", params={"token": token}, json=patch)).status_code == 204
    restarted = await offer(client, token, await fresh_offer() | {"pc_id": pc_id, "restart_pc": True})
    assert restarted.status_code == 200, restarted.text
    refused(await offer(client, other, await fresh_offer()), 403, "replica_not_ready")


async def test_a_peer_failing_mid_close_is_404_with_cors(rw_engine, deps, client, monkeypatch):
    ids = await web_tenant(rw_engine)
    _, token = await web_call(rw_engine, deps, ids)
    pc_id = (await offer(client, token, await fresh_offer())).json()["pc_id"]

    async def closing(*args: Any) -> Any:
        raise RuntimeError("InvalidStateError: the peer is closing")

    monkeypatch.setattr(deps.peers, "renegotiate", closing)
    monkeypatch.setattr(deps.peers, "add_candidates", closing)
    origin = {"Origin": APP_ORIGIN}
    body = await fresh_offer() | {"pc_id": pc_id}
    again = await client.post("/webrtc/local/offer", params={"token": token}, json=body, headers=origin)
    refused(again, 404, "peer_not_found")
    assert again.headers["access-control-allow-origin"] == APP_ORIGIN
    patch = {"pc_id": pc_id, "candidates": [{"candidate": "", "sdp_mid": "0", "sdp_mline_index": 0}]}
    patched = await client.patch("/webrtc/local/offer", params={"token": token}, json=patch, headers=origin)
    refused(patched, 404, "peer_not_found")
    assert patched.headers["access-control-allow-origin"] == APP_ORIGIN


async def test_a_superseded_call_token_is_already_claimed(rw_engine, deps, client):
    ids, author = await web_tenant(rw_engine), Actor("user", uuid4())
    old_id, old = await web_call(rw_engine, deps, ids, author)
    _, new = await web_call(rw_engine, deps, ids, author)
    refused(await offer(client, old, await fresh_offer()), 409, "already_claimed")
    assert (await row(rw_engine, ids.tenant_id, old_id)).ended_reason == "other"
    assert len(deps.peers) == 0
    assert (await offer(client, new, await fresh_offer())).status_code == 200
