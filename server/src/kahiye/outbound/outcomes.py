from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from kahiye.contracts import ComplianceSnapshot
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import Call, CallEvent
from kahiye.postcall import release_slot
from kahiye.postcall.finalize import next_event_seq

OUTBOUND_OPEN = ("dialing", "dialing_unknown")
CONCURRENCY_BACKOFF = (timedelta(seconds=30), timedelta(seconds=60), timedelta(seconds=120))
CARRIER_COLUMNS = (
    "carrier_request_id",
    "carrier_call_id",
    "placed_at",
    "engine_replica",
    "carrier_cause_code",
    "carrier_ended_at",
    "billable_seconds",
)


async def add_event(
    conn: AsyncConnection, call_id: UUID, tenant_id: UUID, type_: str, payload: Mapping[str, Any]
) -> None:
    await conn.execute(
        insert(CallEvent).values(
            id=new_id(),
            tenant_id=tenant_id,
            call_id=call_id,
            seq=await next_event_seq(conn, call_id),
            type=type_,
            payload=dict(payload),
        )
    )


async def _transition(conn: AsyncConnection, call_id: UUID, from_statuses: Sequence[str], **values: Any) -> bool:
    won = update(Call).where(Call.id == call_id, Call.status.in_(from_statuses)).values(**values).returning(Call.id)
    return await conn.scalar(won) is not None


async def block_call(
    conn: AsyncConnection, *, call_id: UUID, tenant_id: UUID, snapshot: ComplianceSnapshot, now: datetime
) -> bool:
    won = await _transition(
        conn,
        call_id,
        ("queued",),
        status="blocked",
        ended_reason="compliance_blocked",
        ended_at=now,
        compliance_snapshot=snapshot.model_dump(mode="json"),
    )
    if won:
        await add_event(conn, call_id, tenant_id, "compliance_blocked", {"reason_code": snapshot.reason_code})
    return won


async def reschedule_call(
    conn: AsyncConnection, *, call_id: UUID, not_before: datetime, snapshot: ComplianceSnapshot
) -> bool:
    return await _transition(
        conn, call_id, ("queued",), not_before=not_before, compliance_snapshot=snapshot.model_dump(mode="json")
    )


async def fail_call(
    conn: AsyncConnection,
    *,
    call_id: UUID,
    tenant_id: UUID,
    from_statuses: Sequence[str],
    event: Literal["placement_failed", "placement_unresolved"],
    error: str | None,
    now: datetime,
) -> bool:
    won = await _transition(
        conn, call_id, from_statuses, status="failed", ended_reason="failed_to_initiate", ended_at=now
    )
    if won:
        await release_slot(conn, call_id, "not_connected")
        await add_event(conn, call_id, tenant_id, event, {"error": error})
    return won


async def mark_not_connected(
    conn: AsyncConnection,
    *,
    call_id: UUID,
    ended_reason: Literal["no_answer", "busy", "callee_rejected", "other"],
    ended_at: datetime,
) -> bool:
    won = await _transition(
        conn, call_id, OUTBOUND_OPEN, status="not_connected", ended_reason=ended_reason, ended_at=ended_at
    )
    if won:
        await release_slot(conn, call_id, "not_connected")
    return won


async def requeue_after_concurrency(
    conn: AsyncConnection, *, call_id: UUID, tenant_id: UUID, now: datetime
) -> Literal["requeued", "failed", "skipped"]:
    rejected = (
        select(func.count())
        .select_from(CallEvent)
        .where(CallEvent.call_id == call_id, CallEvent.type == "carrier_concurrency_rejected")
    )
    n = await conn.scalar(rejected) or 0
    if n >= len(CONCURRENCY_BACKOFF):
        won = await fail_call(
            conn,
            call_id=call_id,
            tenant_id=tenant_id,
            from_statuses=OUTBOUND_OPEN,
            event="placement_failed",
            error="carrier concurrency",
            now=now,
        )
        return "failed" if won else "skipped"
    ids = (await conn.execute(select(Call.carrier_request_id, Call.carrier_call_id).where(Call.id == call_id))).one()
    cleared = dict.fromkeys(CARRIER_COLUMNS)
    if not await _transition(
        conn, call_id, OUTBOUND_OPEN, status="queued", not_before=now + CONCURRENCY_BACKOFF[n], **cleared
    ):
        return "skipped"
    await release_slot(conn, call_id, "not_connected")
    attempt = {"attempt": n + 1, "request_uuid": ids.carrier_request_id, "call_uuid": ids.carrier_call_id}
    await add_event(conn, call_id, tenant_id, "carrier_concurrency_rejected", attempt)
    return "requeued"
