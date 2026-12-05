from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import procrastinate
import structlog
from sqlalchemy import ColumnElement, bindparam, case, exists, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import Call, CallEvent, Contact
from kahiye.telephony.plivo.adapter import CAUSE_DETAIL

LIVE_STATUSES = ("routing", "answering", "in_progress")
logger = structlog.get_logger()


def _merged(column: Any, values: Mapping[str, Any] | None) -> ColumnElement[Any]:
    empty = bindparam(None, {}, type_=JSONB)
    return func.coalesce(column, empty).op("||", return_type=JSONB)(bindparam(None, dict(values or {}), type_=JSONB))


async def next_event_seq(conn: AsyncConnection, call_id: UUID) -> int:
    last = select(func.coalesce(func.max(CallEvent.seq), 0)).where(CallEvent.call_id == call_id)
    return (await conn.scalar(last) or 0) + 1


async def record_carrier_error(
    conn: AsyncConnection, call_id: UUID, tenant_id: UUID, *, code: str | None, detail: str | None
) -> None:
    recorded = exists().where(CallEvent.call_id == call_id, CallEvent.type == "carrier_error")
    if await conn.scalar(select(recorded)):
        return
    await conn.execute(
        insert(CallEvent).values(
            id=new_id(),
            tenant_id=tenant_id,
            call_id=call_id,
            seq=await next_event_seq(conn, call_id),
            type="carrier_error",
            payload={"code": code, "detail": detail},
        )
    )


async def finalise_call(
    conn: AsyncConnection,
    *,
    call_id: UUID,
    ended_reason: str,
    source: str,
    ended_at: datetime | None = None,
    latency: Mapping[str, Any] | None = None,
    usage: Mapping[str, Any] | None = None,
    event_seq: int | None = None,
    from_statuses: Sequence[str] = LIVE_STATUSES,
    fields: Mapping[str, Any] | None = None,
) -> bool:
    reason: str | ColumnElement[str] = ended_reason
    if ended_reason == "callee_hangup":
        reason = case((Call.carrier_cause_code.in_(tuple(CAUSE_DETAIL)), "carrier_error"), else_=ended_reason)
    values: dict[str, Any] = {
        "status": "ended",
        "ended_reason": reason,
        "ended_at": ended_at or func.now(),
        "post_call_status": "pending",
        "latency": _merged(Call.latency, latency),
        "usage": _merged(Call.usage, usage),
    }
    if fields:
        values["fields"] = _merged(Call.fields, fields)
    ended = await conn.execute(
        update(Call)
        .where(Call.id == call_id, Call.status.in_(from_statuses))
        .values(values)
        .returning(
            Call.tenant_id,
            Call.ended_reason,
            Call.carrier_cause_code,
            Call.contact_id,
            Call.is_test,
            Call.media_started_at,
            Call.ended_at,
        )
    )
    if (row := ended.one_or_none()) is None:
        return False
    if row.contact_id is not None and not row.is_test and row.media_started_at is not None:
        await conn.execute(
            update(Contact)
            .where(Contact.id == row.contact_id)
            .values(calls_count=Contact.calls_count + 1, last_called_at=row.ended_at)
        )
    await conn.execute(
        insert(CallEvent).values(
            id=new_id(),
            tenant_id=row.tenant_id,
            call_id=call_id,
            seq=event_seq if event_seq is not None else await next_event_seq(conn, call_id),
            type="call_ended",
            payload={"ended_reason": row.ended_reason, "source": source},
        )
    )
    if row.ended_reason != ended_reason:
        detail = CAUSE_DETAIL[row.carrier_cause_code]
        logger.info("ended_reason_reclassified", call_id=str(call_id), code=row.carrier_cause_code, detail=detail)
        await record_carrier_error(conn, call_id, row.tenant_id, code=row.carrier_cause_code, detail=detail)
    return True


async def lock_tenant_admission(conn: AsyncConnection, tenant_id: UUID) -> None:
    await conn.execute(
        text("select pg_advisory_xact_lock(hashtext('tenant_admission:' || :tenant))"), {"tenant": str(tenant_id)}
    )


async def reserve_slot(
    conn: AsyncConnection, call_id: UUID, tenant_id: UUID, direction: Literal["inbound", "outbound", "web"]
) -> str | None:
    return await conn.scalar(
        text("select platform.reserve_engine_slot(:call_id, :tenant_id, :direction)"),
        {"call_id": call_id, "tenant_id": tenant_id, "direction": direction},
    )


async def release_slot(conn: AsyncConnection, call_id: UUID, reason: str) -> None:
    await conn.execute(
        text("select platform.release_engine_slot(:call_id, :reason)"), {"call_id": call_id, "reason": reason}
    )


async def defer_postcall(jobs: procrastinate.App, *, call_id: UUID, tenant_id: UUID) -> None:
    from kahiye.jobs import defer

    await defer(jobs, "postcall", queueing_lock=f"postcall:{call_id}", call_id=str(call_id), tenant_id=str(tenant_id))


async def finish_call(
    db: AsyncEngine,
    jobs: procrastinate.App,
    *,
    tenant_id: UUID,
    call_id: UUID,
    ended_reason: str,
    slot_reason: str,
    source: str,
    latency: Mapping[str, Any] | None = None,
    usage: Mapping[str, Any] | None = None,
    event_seq: int | None = None,
    fields: Mapping[str, Any] | None = None,
) -> bool:
    async with tenant_tx(db, tenant_id) as conn:
        won = await finalise_call(
            conn,
            call_id=call_id,
            ended_reason=ended_reason,
            source=source,
            latency=latency,
            usage=usage,
            event_seq=event_seq,
            fields=fields,
        )
        await release_slot(conn, call_id, slot_reason)
    if won:
        await defer_postcall(jobs, call_id=call_id, tenant_id=tenant_id)
    return won
