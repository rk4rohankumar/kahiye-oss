from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar, Literal, Protocol
from uuid import UUID

from starlette.websockets import WebSocket


@dataclass(frozen=True)
class WebhookRequest:
    method: str
    url: str
    headers: Mapping[str, str]
    params: Mapping[str, str]


@dataclass(frozen=True)
class CarrierCreds:
    carrier_account_id: UUID
    auth_id: str
    auth_token: str = field(repr=False)
    api_base: str


@dataclass(frozen=True)
class InboundCall:
    carrier_call_id: str
    from_e164: str | None
    to_e164: str | None
    direction: Literal["inbound", "outbound"]


@dataclass(frozen=True)
class CallStatusEvent:
    carrier_call_id: str
    to_e164: str | None
    cause_code: str | None
    carrier_error: Literal["anchoring", "concurrency"] | None
    billable_seconds: int | None
    answered_at: datetime | None
    ended_at: datetime | None
    request_uuid: str | None = None
    not_connected_reason: Literal["no_answer", "busy", "callee_rejected"] | None = None

    @property
    def ended_reason(self) -> Literal["callee_hangup", "carrier_error"]:
        return "carrier_error" if self.carrier_error else "callee_hangup"


@dataclass(frozen=True)
class CarrierCallState:
    status: Literal["live", "ended", "unknown"]
    billable_seconds: int | None = None
    cause_code: str | None = None
    ended_at: datetime | None = None


@dataclass(frozen=True)
class OutboundPlacement:
    from_e164: str
    to_e164: str
    answer_url: str = field(repr=False)
    hangup_url: str = field(repr=False)
    ring_timeout_s: int
    time_limit_s: int


@dataclass(frozen=True)
class PlacedCall:
    request_uuid: str
    response_keys: tuple[str, ...] = ()


class PlacementError(Exception):
    pass


class DefinitePlacementError(PlacementError):
    pass


class AmbiguousPlacementError(PlacementError):
    pass


class CarrierConcurrencyError(PlacementError):
    pass


@dataclass(frozen=True)
class StreamStart:
    call_id: str
    stream_id: str
    account_id: str
    encoding: str
    sample_rate: int


@dataclass(frozen=True)
class StreamOpts:
    status_callback_url: str
    stream_timeout_s: int


@dataclass(frozen=True)
class CarrierResponse:
    body: str
    media_type: str = "application/xml"


class StreamStartError(Exception):
    pass


class CarrierAdapter(Protocol):
    provider: ClassVar[str]

    def verify_webhook(self, req: WebhookRequest, creds: CarrierCreds) -> bool: ...

    def parse_inbound(self, req: WebhookRequest) -> InboundCall: ...

    def parse_status(self, req: WebhookRequest) -> CallStatusEvent: ...

    def stream_response(self, ws_url: str, opts: StreamOpts) -> CarrierResponse: ...

    def busy_response(
        self, dial_e164: str | None, caller_id_e164: str, play_url: str | None = None
    ) -> CarrierResponse: ...

    def hangup_response(self) -> CarrierResponse: ...

    def transfer_response(self, caller_id_e164: str, target_e164: str) -> CarrierResponse: ...

    async def transfer(self, creds: CarrierCreds, carrier_call_id: str, xml_url: str) -> int: ...

    async def stop_stream(self, creds: CarrierCreds, carrier_call_id: str) -> None: ...

    async def hangup(self, creds: CarrierCreds, carrier_call_id: str) -> None: ...

    async def place_call(self, creds: CarrierCreds, req: OutboundPlacement) -> PlacedCall: ...

    async def lookup_call(self, creds: CarrierCreds, request_or_call_id: str) -> CarrierCallState: ...

    async def read_stream_start(self, ws: WebSocket, *, timeout_s: float = 5.0) -> StreamStart: ...
