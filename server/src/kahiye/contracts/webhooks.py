from typing import Final, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from kahiye.contracts.common import Contract

WEBHOOK_VERSION: Final = "2026-10-01"
EVENT_ID_PATTERN: Final = r"^evt_[0-9a-f]{20}$"


class WebhookContact(Contract):
    id: UUID
    external_id: str | None = None


class CallEscalatedData(Contract):
    call_id: UUID
    contact: WebhookContact | None = None
    source: Literal["tool", "phrase"]
    reason: str | None = None
    phrase: str | None = None
    target_label: str
    transfer_status: Literal["connected", "failed"]


class WebhookEvent(Contract):
    id: str = Field(pattern=EVENT_ID_PATTERN)
    type: Literal["call.escalated"]
    version: Literal["2026-10-01"] = WEBHOOK_VERSION
    occurred_at: AwareDatetime
    tenant_id: UUID
    data: CallEscalatedData
