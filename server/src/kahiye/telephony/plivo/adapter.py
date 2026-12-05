import asyncio
import json
from typing import ClassVar, Literal

import httpx
from starlette.websockets import WebSocket, WebSocketDisconnect

from kahiye.core.phone import plivo_e164
from kahiye.telephony.base import (
    CallStatusEvent,
    CarrierCallState,
    CarrierCreds,
    CarrierResponse,
    InboundCall,
    OutboundPlacement,
    PlacedCall,
    StreamOpts,
    StreamStart,
    StreamStartError,
    WebhookRequest,
)
from kahiye.telephony.plivo.rest import (
    hangup_call,
    lookup_call,
    make_call,
    parse_plivo_time,
    stop_stream,
    transfer_call,
)
from kahiye.telephony.plivo.signature import verify_v3
from kahiye.telephony.plivo.xml import busy_xml, hangup_xml, stream_xml, transfer_dial_xml

CAUSE_DETAIL: dict[str, Literal["anchoring", "concurrency"]] = {
    "4590": "anchoring",
    "2070": "anchoring",
    "5030": "concurrency",
}
NOT_CONNECTED: dict[str, Literal["no_answer", "busy"]] = {
    "busy": "busy",
    "no-answer": "no_answer",
    "timeout": "no_answer",
}


class PlivoAdapter:
    provider: ClassVar[str] = "plivo"

    def __init__(self, http: httpx.AsyncClient):
        self.http = http

    def verify_webhook(self, req: WebhookRequest, creds: CarrierCreds) -> bool:
        nonce, signatures = req.headers.get("x-plivo-signature-v3-nonce"), req.headers.get("x-plivo-signature-v3")
        return verify_v3(creds.auth_token, req.method, req.url, req.params, nonce, signatures)

    def parse_inbound(self, req: WebhookRequest) -> InboundCall:
        params = req.params
        direction = "inbound" if params.get("Direction") == "inbound" else "outbound"
        return InboundCall(
            params.get("CallUUID", ""), plivo_e164(params.get("From")), plivo_e164(params.get("To")), direction
        )

    def parse_status(self, req: WebhookRequest) -> CallStatusEvent:
        params = req.params
        code = params.get("HangupCauseCode") or None
        bill = params.get("BillDuration", "")
        rejected = "reject" in params.get("HangupCauseName", "").casefold()
        return CallStatusEvent(
            carrier_call_id=params.get("CallUUID", ""),
            to_e164=plivo_e164(params.get("To")),
            cause_code=code,
            carrier_error=CAUSE_DETAIL.get(code) if code else None,
            billable_seconds=int(bill) if bill.isdigit() else None,
            answered_at=parse_plivo_time(params.get("AnswerTime", "")),
            ended_at=parse_plivo_time(params.get("EndTime", "")),
            request_uuid=params.get("RequestUUID") or None,
            not_connected_reason="callee_rejected" if rejected else NOT_CONNECTED.get(params.get("CallStatus", "")),
        )

    def stream_response(self, ws_url: str, opts: StreamOpts) -> CarrierResponse:
        return CarrierResponse(stream_xml(ws_url, opts.status_callback_url, opts.stream_timeout_s))

    def busy_response(self, dial_e164: str | None, caller_id_e164: str, play_url: str | None = None) -> CarrierResponse:
        return CarrierResponse(busy_xml(dial_e164, caller_id_e164, play_url) if dial_e164 else hangup_xml())

    def hangup_response(self) -> CarrierResponse:
        return CarrierResponse(hangup_xml())

    def transfer_response(self, caller_id_e164: str, target_e164: str) -> CarrierResponse:
        return CarrierResponse(transfer_dial_xml(caller_id_e164, target_e164))

    async def transfer(self, creds: CarrierCreds, carrier_call_id: str, xml_url: str) -> int:
        return await transfer_call(self.http, creds, carrier_call_id, xml_url)

    async def stop_stream(self, creds: CarrierCreds, carrier_call_id: str) -> None:
        await stop_stream(self.http, creds, carrier_call_id)

    async def hangup(self, creds: CarrierCreds, carrier_call_id: str) -> None:
        await hangup_call(self.http, creds, carrier_call_id)

    async def place_call(self, creds: CarrierCreds, req: OutboundPlacement) -> PlacedCall:
        return await make_call(self.http, creds, req)

    async def lookup_call(self, creds: CarrierCreds, request_or_call_id: str) -> CarrierCallState:
        return await lookup_call(self.http, creds, request_or_call_id)

    async def read_stream_start(self, ws: WebSocket, *, timeout_s: float = 5.0) -> StreamStart:
        try:
            async with asyncio.timeout(timeout_s):
                message = json.loads(await ws.receive_text())
        except TimeoutError as err:
            raise StreamStartError(f"no start event within {timeout_s} s") from err
        except (WebSocketDisconnect, KeyError, ValueError) as err:
            raise StreamStartError("unreadable first message") from err
        event = message.get("event") if isinstance(message, dict) else message
        if event != "start":
            label = repr(event) if isinstance(message, dict) and isinstance(event, str) else type(event).__name__
            raise StreamStartError(f"expected a start event, got {label}")
        try:
            start = message["start"]
            media = start["mediaFormat"]
            return StreamStart(
                start["callId"], start["streamId"], start["accountId"], media["encoding"], media["sampleRate"]
            )
        except (KeyError, TypeError) as err:
            raise StreamStartError("malformed start event") from err
