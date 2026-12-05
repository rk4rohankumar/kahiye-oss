import base64
import binascii
from datetime import datetime
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import and_, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.contracts.opsapi import (
    AuditEntry,
    AuditPage,
    CallDetail,
    CallPage,
    CallSensitive,
    CallSummary,
    EventView,
    TurnView,
    WebhookDeliveryView,
)
from kahiye.core.audit import Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.models.auth import User
from kahiye.core.models.runtime import Call, CallEvent, CallSnapshot, CallTurn
from kahiye.core.models.tenancy import AuditLog
from kahiye.core.storage import in_tenant_prefix

__all__ = [
    "BadCursor",
    "NoRecording",
    "UnknownCall",
    "call_detail",
    "call_sensitive",
    "list_audit",
    "list_calls",
    "recording_key",
]

SUMMARY = (
    Call.id,
    Call.direction,
    Call.status,
    Call.ended_reason,
    Call.from_e164,
    Call.to_e164,
    Call.agent_version_id,
    Call.requested_at,
    Call.answered_at,
    Call.ended_at,
    Call.billable_seconds,
    Call.cost_inr,
    Call.is_test,
)
MAX_DELIVERIES = 100
logger = structlog.get_logger()


class UnknownCall(Exception):
    pass


class NoRecording(Exception):
    pass


class BadCursor(Exception):
    pass


def encode_cursor(at: datetime, row_id: UUID) -> str:
    return base64.urlsafe_b64encode(f"{at.isoformat()}|{row_id}".encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        at, row_id = raw.split("|")
        when, ident = datetime.fromisoformat(at), UUID(row_id)
    except (ValueError, binascii.Error, UnicodeDecodeError) as err:
        raise BadCursor from err
    if when.tzinfo is None:
        raise BadCursor
    return when, ident


async def list_calls(
    engine: AsyncEngine,
    tenant_id: UUID,
    *,
    cursor: str | None,
    limit: int,
    direction: str | None,
    status: str | None,
) -> CallPage:
    query = select(*SUMMARY).order_by(Call.requested_at.desc(), Call.id.desc()).limit(limit + 1)
    if cursor is not None:
        at, row_id = decode_cursor(cursor)
        query = query.where(tuple_(Call.requested_at, Call.id) < tuple_(at, row_id))
    if direction is not None:
        query = query.where(Call.direction == direction)
    if status is not None:
        query = query.where(Call.status == status)
    async with tenant_tx(engine, tenant_id) as conn:
        rows = (await conn.execute(query)).all()
    items = [CallSummary.model_validate(row._asdict()) for row in rows[:limit]]
    more = len(rows) > limit
    return CallPage(items=items, next_cursor=encode_cursor(items[-1].requested_at, items[-1].id) if more else None)


async def call_detail(engine: AsyncEngine, tenant_id: UUID, call_id: UUID) -> CallDetail:
    async with tenant_tx(engine, tenant_id) as conn:
        row = (
            await conn.execute(
                select(*SUMMARY, Call.latency, Call.usage, Call.recording_status, Call.persona_version_id).where(
                    Call.id == call_id
                )
            )
        ).first()
        if row is None:
            raise UnknownCall
        deliveries = await conn.execute(
            text(
                "SELECT event_type, status, attempt, last_status_code FROM app.webhook_deliveries "
                "WHERE payload_ref->>'call_id' = :cid ORDER BY created_at, id LIMIT :cap"
            ),
            {"cid": str(call_id), "cap": MAX_DELIVERIES},
        )
        views = [WebhookDeliveryView(**d._asdict()) for d in deliveries]
    return CallDetail.model_validate(row._asdict() | {"webhook_deliveries": views})


async def _sensitive(conn: AsyncConnection, call_id: UUID) -> CallSensitive:
    call = (await conn.execute(select(Call.routing_trace, Call.fields).where(Call.id == call_id))).first()
    if call is None:
        raise UnknownCall
    turns = (await conn.execute(select(CallTurn).where(CallTurn.call_id == call_id).order_by(CallTurn.seq))).all()
    events = (await conn.execute(select(CallEvent).where(CallEvent.call_id == call_id).order_by(CallEvent.seq))).all()
    compiled = await conn.scalar(select(CallSnapshot.compiled).where(CallSnapshot.call_id == call_id))
    return CallSensitive(
        turns=[TurnView.model_validate(t, from_attributes=True) for t in turns],
        events=[EventView.model_validate(e, from_attributes=True) for e in events],
        routing_trace=call.routing_trace,
        compiled=compiled,
        fields=call.fields or {},
    )


async def call_sensitive(engine: AsyncEngine, tenant_id: UUID, call_id: UUID, actor: Actor) -> CallSensitive:
    async with tenant_tx(engine, tenant_id) as conn:
        result = await _sensitive(conn, call_id)
        await write_audit(conn, tenant_id, actor, "call.viewed", "call", str(call_id))
    return result


async def recording_key(engine: AsyncEngine, tenant_id: UUID, call_id: UUID, actor: Actor, expires_s: int) -> str:
    """The object key of an uploaded recording; the mint is audited in the same transaction."""
    async with tenant_tx(engine, tenant_id) as conn:
        row = (await conn.execute(select(Call.recording_status, Call.recording_key).where(Call.id == call_id))).first()
        if row is None:
            raise UnknownCall
        if row.recording_status != "uploaded" or not row.recording_key:
            raise NoRecording
        if not in_tenant_prefix(row.recording_key, tenant_id):
            logger.error("recording_key_outside_tenant", tenant_id=str(tenant_id), call_id=str(call_id))
            raise NoRecording
        await write_audit(
            conn, tenant_id, actor, "call.recording_url_minted", "call", str(call_id), after={"expires_s": expires_s}
        )
    return row.recording_key


async def list_audit(
    engine: AsyncEngine, tenant_id: UUID, *, cursor: str | None, limit: int, action: str | None
) -> AuditPage:
    columns: list[Any] = [
        AuditLog.id,
        AuditLog.created_at,
        AuditLog.actor_kind,
        AuditLog.actor_id,
        User.email.label("actor_email"),
        AuditLog.action,
        AuditLog.resource_type,
        AuditLog.resource_id,
        AuditLog.before,
        AuditLog.after,
        AuditLog.ip,
    ]
    query = (
        select(*columns)
        .outerjoin(User, and_(AuditLog.actor_kind == "user", User.id == AuditLog.actor_id))
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(limit + 1)
    )
    if cursor is not None:
        at, row_id = decode_cursor(cursor)
        query = query.where(tuple_(AuditLog.created_at, AuditLog.id) < tuple_(at, row_id))
    if action is not None:
        query = query.where(AuditLog.action == action)
    async with tenant_tx(engine, tenant_id) as conn:
        rows = (await conn.execute(query)).all()
    items = [AuditEntry.model_validate(r._asdict() | {"ip": None if r.ip is None else str(r.ip)}) for r in rows[:limit]]
    more = len(rows) > limit
    return AuditPage(items=items, next_cursor=encode_cursor(items[-1].created_at, items[-1].id) if more else None)
