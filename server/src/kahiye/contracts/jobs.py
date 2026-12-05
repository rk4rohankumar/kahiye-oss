from uuid import UUID

from kahiye.contracts.common import Contract


class PrerenderJob(Contract):
    tenant_id: UUID
    agent_id: UUID | None = None


class FallbackJob(Contract):
    tenant_id: UUID


class PostCallJob(Contract):
    call_id: UUID
    tenant_id: UUID


class DialJob(Contract):
    call_id: UUID
    tenant_id: UUID


class DeliverJob(Contract):
    delivery_id: UUID
    tenant_id: UUID
