import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
import respx
from golden import golden_events
from plivo_forms import answer_form, hangup_form, sign_post, stream_status_form
from starlette.websockets import WebSocket

from kahiye.telephony.base import (
    CarrierAdapter,
    CarrierCallState,
    CarrierCreds,
    CarrierResponse,
    InboundCall,
    StreamOpts,
    StreamStart,
    StreamStartError,
    WebhookRequest,
)
from kahiye.telephony.plivo.adapter import CAUSE_DETAIL, NOT_CONNECTED, PlivoAdapter
from kahiye.telephony.plivo.applications import PLIVO_API_BASE

BASE = "https://voice.example.test"
CALL_UUID = "00000000-0000-4000-8000-000000000001"
STREAM_ID = "11111111-1111-4111-8111-111111111101"
CREDS = CarrierCreds(
    UUID("0199a6f0-0000-7000-8000-000000000080"), "MAXXXXXXXXXXXXXXXXXX", "plivo-test-token", PLIVO_API_BASE
)
HEADER = '<?xml version="1.0" encoding="UTF-8"?>'


@pytest.fixture
async def adapter() -> AsyncIterator[PlivoAdapter]:
    async with httpx.AsyncClient() as http:
        yield PlivoAdapter(http)


def request(path: str, params: dict[str, str], *, url: str | None = None) -> WebhookRequest:
    return WebhookRequest("POST", url or BASE + path, sign_post(BASE + path, params), params)


def golden_request(kind: str, path: str) -> WebhookRequest:
    event = golden_events(kind)[0]
    return request(path, event["params"])


async def socket_receiving(*texts: str) -> WebSocket:
    inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    for message in [{"type": "websocket.connect"}, *({"type": "websocket.receive", "text": t} for t in texts)]:
        inbox.put_nowait(message)

    async def send(message: Any) -> None:
        pass

    websocket = WebSocket({"type": "websocket", "path": "/ws", "headers": []}, inbox.get, send)
    await websocket.accept()
    return websocket


def test_parse_inbound_normalises_the_golden_answer(adapter: PlivoAdapter):
    call = adapter.parse_inbound(golden_request("answer", "/plivo/answer"))
    assert call == InboundCall(golden_events("answer")[0]["call_uuid"], "+919000000002", "+919000000001", "inbound")
    outbound = request("/plivo/answer", answer_form(CALL_UUID, from_="anonymous") | {"Direction": "outbound"})
    assert adapter.parse_inbound(outbound) == InboundCall(CALL_UUID, None, "+919000000001", "outbound")


def test_parse_status_reads_the_golden_hangup(adapter: PlivoAdapter):
    event = adapter.parse_status(golden_request("hangup", "/plivo/hangup"))
    assert (event.carrier_call_id, event.to_e164) == (golden_events("hangup")[0]["call_uuid"], "+919000000001")
    assert (event.billable_seconds, event.cause_code, event.carrier_error) == (30, "4000", None)
    assert event.answered_at == datetime(2026, 9, 27, 8, 21, 20, tzinfo=UTC)
    assert event.ended_at == datetime(2026, 9, 27, 8, 21, 42, tzinfo=UTC)
    assert event.ended_reason == "callee_hangup"


def test_parse_status_of_a_cancelled_call_has_no_answer_time(adapter: PlivoAdapter):
    cancel = next(e for e in golden_events("hangup") if e["params"]["CallStatus"] == "cancel")
    event = adapter.parse_status(request("/plivo/hangup", cancel["params"]))
    assert (event.answered_at, event.billable_seconds) == (None, 0)
    assert event.ended_at == datetime(2026, 9, 27, 9, 38, 33, tzinfo=UTC)


@pytest.mark.parametrize("code, detail", [("4590", "anchoring"), ("2070", "anchoring"), ("5030", "concurrency")])
def test_carrier_error_codes_map_to_their_detail(adapter: PlivoAdapter, code, detail):
    event = adapter.parse_status(request("/plivo/hangup", hangup_form(CALL_UUID, HangupCauseCode=code)))
    assert (event.cause_code, event.carrier_error, event.ended_reason) == (code, detail, "carrier_error")
    assert CAUSE_DETAIL == {"4590": "anchoring", "2070": "anchoring", "5030": "concurrency"}


@pytest.mark.parametrize(
    "call_status, cause_name, reason",
    [
        ("busy", "Busy Line", "busy"),
        ("no-answer", "No Answer", "no_answer"),
        ("timeout", "Ring Timeout Reached", "no_answer"),
        ("failed", "Rejected", "callee_rejected"),
        ("busy", "Rejected", "callee_rejected"),
        ("no-answer", "Ring Timeout Reached", "no_answer"),
        ("completed", "Normal Hangup", None),
        ("failed", "Concurrency Limit Breached", None),
        ("weird", "Unknown", None),
    ],
)
def test_parse_status_maps_not_connected_outcomes(adapter: PlivoAdapter, call_status, cause_name, reason):
    form = hangup_form(CALL_UUID, CallStatus=call_status, HangupCauseName=cause_name)
    assert adapter.parse_status(request("/plivo/hangup", form)).not_connected_reason == reason
    assert NOT_CONNECTED == {"busy": "busy", "no-answer": "no_answer", "timeout": "no_answer"}


def test_parse_status_reads_request_uuid(adapter: PlivoAdapter):
    inbound = adapter.parse_status(golden_request("hangup", "/plivo/hangup"))
    assert (inbound.request_uuid, inbound.not_connected_reason) == (None, None)
    form = hangup_form(CALL_UUID, RequestUUID="22222222-2222-4222-8222-222222222201")
    assert adapter.parse_status(request("/plivo/hangup", form)).request_uuid == "22222222-2222-4222-8222-222222222201"
    assert adapter.parse_status(request("/plivo/hangup", hangup_form(CALL_UUID, RequestUUID=""))).request_uuid is None


def test_verify_webhook_uses_the_public_url_not_the_local_one(adapter: PlivoAdapter):
    form = answer_form(CALL_UUID)
    assert adapter.verify_webhook(request("/plivo/answer", form), CREDS)
    local = request("/plivo/answer", form, url="http://127.0.0.1:8101/plivo/answer")
    assert not adapter.verify_webhook(local, CREDS)


def test_every_fixture_form_verifies_over_its_route(adapter: PlivoAdapter):
    forms = {
        "/plivo/answer": answer_form(CALL_UUID),
        "/plivo/hangup": hangup_form(CALL_UUID),
        "/plivo/stream-status/v1.TOKEN.MAC": stream_status_form(CALL_UUID, STREAM_ID),
    }
    assert [adapter.verify_webhook(request(path, form), CREDS) for path, form in forms.items()] == [True, True, True]
    other = CarrierCreds(CREDS.carrier_account_id, CREDS.auth_id, "rotated-token", PLIVO_API_BASE)
    assert not adapter.verify_webhook(request("/plivo/hangup", hangup_form(CALL_UUID)), other)


async def test_read_stream_start_consumes_the_golden_start(adapter: PlivoAdapter):
    first = golden_events("ws_start")[0]
    start = await adapter.read_stream_start(await socket_receiving(first["raw"]))
    message = json.loads(first["raw"])["start"]
    assert start == StreamStart(message["callId"], message["streamId"], "00000000", "audio/x-mulaw", 8000)


async def test_read_stream_start_refuses_a_media_first_message(adapter: PlivoAdapter):
    media = golden_events("ws_in")[0]["raw"]
    with pytest.raises(StreamStartError, match="expected a start event, got 'media'") as refused:
        await adapter.read_stream_start(await socket_receiving(media))
    assert json.loads(media)["media"]["payload"] not in str(refused.value)
    with pytest.raises(StreamStartError, match="expected a start event, got list$"):
        await adapter.read_stream_start(await socket_receiving(json.dumps([media])))
    with pytest.raises(StreamStartError, match="malformed start event"):
        await adapter.read_stream_start(await socket_receiving('{"event": "start"}'))


async def test_read_stream_start_times_out(adapter: PlivoAdapter):
    with pytest.raises(StreamStartError, match="no start event within 0.05 s"):
        await adapter.read_stream_start(await socket_receiving(), timeout_s=0.05)


def test_responses_render_the_three_documents(adapter: PlivoAdapter):
    carrier: CarrierAdapter = adapter
    assert carrier.provider == "plivo"
    stream = carrier.stream_response(f"{BASE}/ws", StreamOpts(f"{BASE}/plivo/stream-status/t", 660))
    assert (stream.media_type, stream.body.count('streamTimeout="660"')) == ("application/xml", 1)
    assert carrier.busy_response("+919000000003", "+919000000001") == CarrierResponse(
        f'{HEADER}<Response><Dial callerId="919000000001"><Number>919000000003</Number></Dial></Response>'
    )
    hangup = CarrierResponse(f"{HEADER}<Response><Hangup/></Response>")
    assert carrier.busy_response(None, "+919000000001") == hangup
    assert carrier.hangup_response() == hangup


async def test_adapter_rest_calls_go_through_its_client(adapter: PlivoAdapter):
    call = f"/v1/Account/MAXXXXXXXXXXXXXXXXXX/Call/{CALL_UUID}/"
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        hangup = plivo.delete(call).respond(204)
        plivo.get(call, params={"status": "live"}).respond(200, json={"call_status": "in-progress"})
        plivo.get(call).respond(404)
        await adapter.hangup(CREDS, CALL_UUID)
        assert await adapter.lookup_call(CREDS, CALL_UUID) == CarrierCallState("live")
    assert hangup.call_count == 1
