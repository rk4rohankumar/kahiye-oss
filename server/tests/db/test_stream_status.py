import re
import time
from uuid import UUID

import httpx
import pytest
from engine_harness import (
    VOICE_BASE,
    SeededTenant,
    engine_client,
    engine_deps,
    engine_settings,
    post_signed,
    seed_inbound_tenant,
)
from factories import heartbeat
from plivo_forms import answer_form, sign_post, stream_status_form
from structlog.testing import capture_logs

from kahiye.core.kms import LocalKms
from kahiye.core.tokens import mint_token

KMS = LocalKms(bytes(range(32)))
CALL_UUID = "00000000-0000-4000-8000-000000000001"
STREAM_ID = "11111111-1111-4111-8111-111111111101"
URLS = re.compile(r'statusCallbackUrl="([^"]+)" statusCallbackMethod="POST">([^<]+)</Stream>')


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
    await heartbeat(rw_engine, "local", cap=6)
    return await seed_inbound_tenant(rw_engine, KMS)


async def stream_urls(client: httpx.AsyncClient) -> tuple[str, str]:
    match = URLS.search((await post_signed(client, "/plivo/answer", answer_form(CALL_UUID))).text)
    assert match is not None
    return match[1], match[2]


async def post_status(
    client: httpx.AsyncClient, callback_url: str, form: dict[str, str], **sign: str
) -> httpx.Response:
    headers = sign_post(callback_url, form, **sign)
    return await client.post(callback_url.removeprefix(VOICE_BASE), data=form, headers=headers)


async def test_stream_status_is_logged_without_the_service_url(client, tenant):
    callback_url, service_url = await stream_urls(client)
    events = []
    for event, error in (("StartStream", ""), ("ClearedAudio", ""), ("DroppedStream", "connection disconnected")):
        form = stream_status_form(
            CALL_UUID, STREAM_ID, Event=event, Error=error, ServiceURL=service_url, status_callback_url=callback_url
        )
        with capture_logs() as logs:
            response = await post_status(client, callback_url, form)
        assert (response.status_code, response.content) == (200, b"")
        events += logs
    assert [(log["event"], log["plivo_event"], log["error"]) for log in events] == [
        ("stream_status", "StartStream", None),
        ("stream_status", "ClearedAudio", None),
        ("stream_status", "DroppedStream", "connection disconnected"),
    ]
    assert {(log["stream_id"], log["carrier_call_id"]) for log in events} == {(STREAM_ID, CALL_UUID)}
    token = callback_url.rsplit("/", 1)[1]
    assert not [log for log in events if any(token in str(v) or "v1." in str(v) for v in log.values())]


async def test_stream_status_with_a_bad_token_is_403(deps, client, tenant):
    callback_url, service_url = await stream_urls(client)
    media_token, callback = service_url.rsplit("/", 1)[1], callback_url.rsplit("/", 1)[1]
    tampered = callback[:-2] + ("B" if callback[-2] != "B" else "C") + callback[-1]
    for token in ("v1.not-a-token", media_token, tampered):
        url = f"{VOICE_BASE}/plivo/stream-status/{token}"
        form = stream_status_form(CALL_UUID, STREAM_ID, status_callback_url=url)
        response = await post_status(client, url, form)
        assert (response.status_code, response.content) == (403, b"")


async def test_stream_status_with_an_expired_token_is_410(deps, client, tenant):
    await stream_urls(client)
    call_id = UUID(int=1)
    expired = mint_token(
        deps.settings,
        call_id=call_id,
        tenant_id=tenant.tenant_id,
        purpose="callback",
        ttl_s=1590,
        now=time.time() - 1600,
    )
    url = f"{VOICE_BASE}/plivo/stream-status/{expired}"
    response = await post_status(client, url, stream_status_form(CALL_UUID, STREAM_ID, status_callback_url=url))
    assert (response.status_code, response.content) == (410, b"")


async def test_stream_status_with_a_bad_signature_is_403(client, tenant):
    callback_url, service_url = await stream_urls(client)
    path = callback_url.removeprefix(VOICE_BASE)
    form = stream_status_form(CALL_UUID, STREAM_ID, ServiceURL=service_url, status_callback_url=callback_url)
    rotated = await post_status(client, callback_url, form, token="rotated-token")
    tampered = await client.post(path, data=form | {"Event": "StopStream"}, headers=sign_post(callback_url, form))
    unsigned = await client.post(path, data=form)
    assert [(r.status_code, r.content) for r in (rotated, tampered, unsigned)] == [(403, b"")] * 3
