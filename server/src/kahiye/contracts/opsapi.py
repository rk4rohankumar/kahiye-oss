from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from kahiye.contracts.common import E164, Contract, Direction, Purpose

Series = Literal["landline_10d", "mobile_10d", "tollfree", "140", "1600", "1601"]


class CarrierAccountView(Contract):
    id: UUID
    provider: str
    auth_id: str


class NumberRegister(Contract):
    e164: E164
    alias: str | None = Field(default=None, max_length=100)
    carrier_account_id: UUID
    series: Series
    purposes: list[Purpose] = Field(min_length=1)
    inbound_reserve_slots: int | None = Field(default=None, ge=0, le=20)
    inbound_default_agent_id: UUID | None = None


class NumberPatch(Contract):
    alias: str | None = Field(default=None, max_length=100)
    inbound_reserve_slots: int | None = Field(default=None, ge=0, le=20)
    inbound_enabled: bool | None = None
    inbound_default_agent_id: UUID | None = None
    paused: bool | None = None


class NumberView(Contract):
    id: UUID
    e164: E164
    alias: str | None
    carrier_account_id: UUID
    series: Series
    purposes: list[Purpose]
    inbound_enabled: bool
    inbound_default_agent_id: UUID | None
    inbound_reserve_slots: int
    paused_at: datetime | None


class CallSummary(Contract):
    id: UUID
    direction: Direction
    status: str
    ended_reason: str | None
    from_e164: str | None
    to_e164: str | None
    agent_version_id: UUID | None
    requested_at: datetime
    answered_at: datetime | None
    ended_at: datetime | None
    billable_seconds: int | None
    cost_inr: Decimal | None
    is_test: bool


class CallPage(Contract):
    items: list[CallSummary]
    next_cursor: str | None


class WebhookDeliveryView(Contract):
    event_type: str
    status: str
    attempt: int
    last_status_code: int | None


class CallDetail(CallSummary):
    latency: dict[str, Any] | None
    usage: dict[str, Any] | None
    recording_status: str
    persona_version_id: UUID | None
    webhook_deliveries: list[WebhookDeliveryView]


class TurnView(Contract):
    seq: int
    role: Literal["user", "assistant"]
    source: Literal["llm", "system", "user"]
    spoken_text: str
    interrupted: bool
    t_start_ms: int | None
    t_end_ms: int | None
    node: str | None
    language: str | None
    latency_ms: int | None


class EventView(Contract):
    seq: int
    type: str
    payload: dict[str, Any]
    created_at: datetime


class CallSensitive(Contract):
    turns: list[TurnView]
    events: list[EventView]
    routing_trace: dict[str, Any] | None
    compiled: dict[str, Any] | None
    fields: dict[str, Any]


class RecordingUrl(Contract):
    url: str
    expires_at: datetime


class AuditEntry(Contract):
    id: UUID
    created_at: datetime
    actor_kind: Literal["user", "api_key", "platform_admin", "system"]
    actor_id: UUID | None
    actor_email: str | None
    action: str
    resource_type: str
    resource_id: str | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    ip: str | None


class AuditPage(Contract):
    items: list[AuditEntry]
    next_cursor: str | None
