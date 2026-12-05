from typing import Any, Literal
from uuid import UUID

import procrastinate
import structlog
from procrastinate.exceptions import ConnectorException
from sqlalchemy import null, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.core.db import DB_UNREACHABLE, tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import Call, CallEvent
from kahiye.core.models.telephony import DncEntry
from kahiye.engine.record import EventRow
from kahiye.jobs.webhooks import defer_delivery
from kahiye.postcall.webhooks import create_event

logger = structlog.get_logger()
# The confirmed person's prepare-time route (`routing_trace.candidates`, Ruling 28), or NULL.
ROUTE = """(select route from jsonb_array_elements(coalesce(routing_trace->'candidates', '[]'::jsonb)) route
  where route->>'contact_id' = cast(:contact_id as text) limit 1)"""
MISMATCH = (
    f"coalesce({ROUTE} is not null"
    f" and {ROUTE}->'agent_version_id' is distinct from routing_trace->'chosen'->'agent_version_id', false)"
)
BIND = text(f"""
update app.calls set
  contact_id = :contact_id,
  routing_trace = case when {MISMATCH} then jsonb_set(
    routing_trace, '{{warnings}}', coalesce(routing_trace->'warnings', '[]'::jsonb) || '["identity_route_mismatch"]'
  ) else routing_trace end
where id = :call_id and contact_id is null and status <> 'ended'
returning {MISMATCH} as mismatch, {ROUTE} as route
""")


async def write_dnc(
    db: AsyncEngine,
    *,
    tenant_id: UUID,
    phone_hmac: bytes,
    call_id: UUID,
    source: Literal["in_call_tool", "in_call_phrase"],
) -> None:
    row = {"id": new_id(), "tenant_id": tenant_id, "phone_hmac": phone_hmac, "source": source, "call_id": call_id}
    async with tenant_tx(db, tenant_id) as conn:
        await conn.execute(
            insert(DncEntry).values(row).on_conflict_do_nothing(index_elements=["tenant_id", "phone_hmac"])
        )


async def commit_next_action(db: AsyncEngine, *, tenant_id: UUID, call_id: UUID, action: dict[str, Any] | None) -> None:
    async with tenant_tx(db, tenant_id) as conn:
        await conn.execute(
            update(Call).where(Call.id == call_id).values(next_action=null() if action is None else action)
        )


async def bind_identity(db: AsyncEngine, *, tenant_id: UUID, call_id: UUID, contact_id: UUID) -> dict[str, Any] | None:
    """Binds the confirmed contact once (§7.5) and flags `identity_route_mismatch` in the same statement; returns
    `{mismatch, route}` (route = the contact's `routing_trace.candidates` entry), or None if bound or ended."""
    async with tenant_tx(db, tenant_id) as conn:
        row = (await conn.execute(BIND, {"call_id": call_id, "contact_id": contact_id})).one_or_none()
    return None if row is None else {"mismatch": row.mismatch, "route": row.route}


async def mark_recording_declined(db: AsyncEngine, *, tenant_id: UUID, call_id: UUID) -> None:
    async with tenant_tx(db, tenant_id) as conn:
        await conn.execute(update(Call).where(Call.id == call_id).values(recording_status="declined"))


async def mark_recording_discarded(db: AsyncEngine, *, tenant_id: UUID, call_id: UUID) -> None:
    async with tenant_tx(db, tenant_id) as conn:
        await conn.execute(update(Call).where(Call.id == call_id).values(recording_status="none"))


async def write_event_now(db: AsyncEngine, *, tenant_id: UUID, call_id: UUID, row: EventRow) -> None:
    values = {"id": new_id(), "tenant_id": tenant_id, "call_id": call_id} | vars(row)
    async with tenant_tx(db, tenant_id) as conn:
        await conn.execute(
            insert(CallEvent).values(values).on_conflict_do_nothing(index_elements=["tenant_id", "call_id", "seq"])
        )


async def escalate_delivery(
    db: AsyncEngine, jobs: procrastinate.App, *, tenant_id: UUID, call_id: UUID, event_seq: int, is_test: bool
) -> list[UUID]:
    ref = {"call_id": str(call_id), "event_seq": event_seq}
    try:
        async with tenant_tx(db, tenant_id) as conn:
            ids = await create_event(
                conn, tenant_id=tenant_id, event_type="call.escalated", payload_ref=ref, queue="urgent", is_test=is_test
            )
        for delivery_id in ids:
            await defer_delivery(jobs, delivery_id, tenant_id, queue="urgent")
    except (ConnectorException, *DB_UNREACHABLE) as err:
        logger.error("escalation_webhook_failed", error=repr(err))
        return []
    return ids
