from dataclasses import dataclass
from urllib.parse import parse_qsl
from uuid import UUID

import structlog
from fastapi import Request, Response
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call, CallEvent
from kahiye.core.models.telephony import PhoneNumber
from kahiye.core.settings import Settings
from kahiye.core.tokens import TokenExpired, TokenInvalid, verify_token
from kahiye.core.urls import voice_url
from kahiye.engine.deps import EngineDeps
from kahiye.outbound.outcomes import OUTBOUND_OPEN, mark_not_connected, requeue_after_concurrency
from kahiye.postcall import LIVE_STATUSES, defer_postcall, finalise_call, record_carrier_error, release_slot
from kahiye.telephony.base import CallStatusEvent, CarrierCreds, WebhookRequest

UNCLAIMED_STATUSES = ("routing", "answering")
logger = structlog.get_logger()


@dataclass(frozen=True)
class ResolvedNumber:
    tenant_id: UUID
    phone_number_id: UUID
    carrier_account_id: UUID
    e164: str


@dataclass(frozen=True)
class HangupRow:
    id: UUID
    status: str
    ended_reason: str | None
    carrier_call_id: str | None
    carrier_request_id: str | None


HANGUP_ROW = (Call.id, Call.status, Call.ended_reason, Call.carrier_call_id, Call.carrier_request_id)


async def read_webhook(request: Request, settings: Settings) -> WebhookRequest:
    body = (await request.body()).decode("utf-8", "replace")
    query = request.url.query
    url = voice_url(settings, request.url.path) + (f"?{query}" if query else "")
    return WebhookRequest(request.method, url, dict(request.headers), dict(parse_qsl(body, keep_blank_values=True)))


async def resolve_number(conn: AsyncConnection, to_e164: str) -> ResolvedNumber | None:
    resolved = await conn.execute(
        text("SELECT tenant_id, phone_number_id, carrier_account_id FROM platform.resolve_inbound_number(:e164)"),
        {"e164": to_e164},
    )
    if (row := resolved.one_or_none()) is None:
        return None
    await conn.execute(text("select set_config('app.tenant_id', :tenant_id, true)"), {"tenant_id": str(row.tenant_id)})
    return ResolvedNumber(row.tenant_id, row.phone_number_id, row.carrier_account_id, to_e164)


async def call_creds(deps: EngineDeps, conn: AsyncConnection, call_id: UUID) -> CarrierCreds | None:
    account = await conn.scalar(
        select(PhoneNumber.carrier_account_id)
        .join(Call, Call.phone_number_id == PhoneNumber.id)
        .where(Call.id == call_id)
    )
    return None if account is None else await deps.secrets.carrier_creds(conn, account)


async def apply_hangup(
    deps: EngineDeps, conn: AsyncConnection, tenant_id: UUID, row: HangupRow, event: CallStatusEvent
) -> bool:
    await conn.execute(
        update(Call)
        .where(Call.id == row.id)
        .values(
            billable_seconds=event.billable_seconds,
            carrier_cause_code=event.cause_code,
            carrier_ended_at=event.ended_at,
            carrier_call_id=func.coalesce(Call.carrier_call_id, event.carrier_call_id or None),
        )
    )
    if row.status in OUTBOUND_OPEN:
        if event.cause_code == "5030":
            await requeue_after_concurrency(conn, call_id=row.id, tenant_id=tenant_id, now=deps.clock())
        else:
            reason = event.not_connected_reason or "other"
            await mark_not_connected(conn, call_id=row.id, ended_reason=reason, ended_at=event.ended_at or deps.clock())
        return False
    ended = row.status in UNCLAIMED_STATUSES
    if ended:
        await finalise_call(conn, call_id=row.id, ended_reason=event.ended_reason, source="hangup_webhook")
        await release_slot(conn, row.id, "unclaimed")
    elif event.carrier_error and row.status == "ended" and row.ended_reason == "callee_hangup":
        await conn.execute(update(Call).where(Call.id == row.id).values(ended_reason="carrier_error"))
    if event.carrier_error and (ended or row.status not in LIVE_STATUSES):
        await record_carrier_error(conn, row.id, tenant_id, code=event.cause_code, detail=event.carrier_error)
    return ended


async def hangup_webhook(deps: EngineDeps, request: Request) -> Response:
    req = await read_webhook(request, deps.settings)
    event = deps.adapter.parse_status(req)
    log = logger.bind(carrier_call_id=event.carrier_call_id)
    if event.to_e164 is None or not event.carrier_call_id:
        log.warning("hangup_for_unknown_number", To=req.params.get("To"))
        return Response()
    async with deps.db.begin() as conn:
        if (number := await resolve_number(conn, event.to_e164)) is None:
            log.warning("hangup_for_unknown_number", To=event.to_e164)
            return Response()
        creds = await deps.secrets.carrier_creds(conn, number.carrier_account_id)
        if not deps.adapter.verify_webhook(req, creds):
            log.warning("hangup_signature_invalid", tenant_id=str(number.tenant_id))
            return Response(status_code=403)
        found = await conn.execute(
            select(*HANGUP_ROW).where(Call.carrier_call_id == event.carrier_call_id).with_for_update()
        )
        if (selected := found.one_or_none()) is None:
            log.info("hangup_for_unknown_call")
            return Response()
        row = HangupRow(*selected)
        ended = await apply_hangup(deps, conn, number.tenant_id, row, event)
    if ended:
        await defer_postcall(deps.jobs, call_id=row.id, tenant_id=number.tenant_id)
    log.info("hangup_recorded", status=row.status, cause_code=event.cause_code, finalised=ended)
    return Response()


def previous_attempt(row: HangupRow, event: CallStatusEvent) -> bool:
    if row.status == "queued":
        return True
    if row.carrier_call_id is not None and row.carrier_call_id != event.carrier_call_id:
        return True
    return None not in (row.carrier_request_id, event.request_uuid) and row.carrier_request_id != event.request_uuid


async def rejected_attempt(conn: AsyncConnection, call_id: UUID, event: CallStatusEvent) -> bool:
    ids = [carrier_id for carrier_id in (event.request_uuid, event.carrier_call_id) if carrier_id]
    payload = CallEvent.payload
    query = select(CallEvent.id).where(
        CallEvent.call_id == call_id,
        CallEvent.type == "carrier_concurrency_rejected",
        or_(payload["request_uuid"].astext.in_(ids), payload["call_uuid"].astext.in_(ids)),
    )
    return bool(ids) and await conn.scalar(query.limit(1)) is not None


async def hangup_token_webhook(deps: EngineDeps, request: Request, token: str) -> Response:
    req = await read_webhook(request, deps.settings)
    try:
        claims = verify_token(deps.settings, token, purpose="callback", now=deps.clock().timestamp())
    except TokenExpired:
        return Response(status_code=410)
    except TokenInvalid:
        return Response(status_code=403)
    event = deps.adapter.parse_status(req)
    log = logger.bind(call_id=str(claims.call_id), carrier_call_id=event.carrier_call_id)
    async with tenant_tx(deps.db, claims.tenant_id) as conn:
        creds = await call_creds(deps, conn, claims.call_id)
        if creds is None or not deps.adapter.verify_webhook(req, creds):
            log.warning("hangup_signature_invalid")
            return Response(status_code=403)
        found = await conn.execute(select(*HANGUP_ROW).where(Call.id == claims.call_id).with_for_update())
        row = HangupRow(*found.one())
        if previous_attempt(row, event) or await rejected_attempt(conn, row.id, event):
            log.info("hangup_for_previous_attempt", status=row.status, request_uuid=event.request_uuid)
            return Response()
        ended = await apply_hangup(deps, conn, claims.tenant_id, row, event)
    if ended:
        await defer_postcall(deps.jobs, call_id=row.id, tenant_id=claims.tenant_id)
    log.info(
        "hangup_recorded",
        status=row.status,
        cause_code=event.cause_code,
        call_status=req.params.get("CallStatus"),
        cause_name=req.params.get("HangupCauseName"),
        finalised=ended,
    )
    return Response()


async def transfer_xml(deps: EngineDeps, request: Request, token: str) -> Response:
    req = await read_webhook(request, deps.settings)
    try:
        claims = verify_token(deps.settings, token, purpose="callback", now=deps.clock().timestamp())
    except TokenExpired:
        return Response(status_code=410)
    except TokenInvalid:
        return Response(status_code=403)
    async with tenant_tx(deps.db, claims.tenant_id) as conn:
        creds = await call_creds(deps, conn, claims.call_id)
        if creds is None or not deps.adapter.verify_webhook(req, creds):
            logger.warning("transfer_xml_signature_invalid", call_id=str(claims.call_id))
            return Response(status_code=403)
        action = await conn.scalar(select(Call.next_action).where(Call.id == claims.call_id))
    if not action or action.get("kind") != "transfer":
        logger.warning("transfer_xml_without_action", call_id=str(claims.call_id))
        return Response(status_code=404)
    logger.info("transfer_xml_served", call_id=str(claims.call_id), method=req.method, target=action["label"])
    response = deps.adapter.transfer_response(action["caller_id_e164"], action["e164"])
    return Response(response.body, media_type=response.media_type)


async def stream_status(deps: EngineDeps, request: Request, token: str) -> Response:
    req = await read_webhook(request, deps.settings)
    try:
        claims = verify_token(deps.settings, token, purpose="callback", now=deps.clock().timestamp())
    except TokenExpired:
        return Response(status_code=410)
    except TokenInvalid:
        return Response(status_code=403)
    async with tenant_tx(deps.db, claims.tenant_id) as conn:
        creds = await call_creds(deps, conn, claims.call_id)
    if creds is None or not deps.adapter.verify_webhook(req, creds):
        return Response(status_code=403)
    logger.info(
        "stream_status",
        plivo_event=req.params.get("Event"),
        stream_id=req.params.get("StreamID"),
        error=req.params.get("Error") or None,
        carrier_call_id=req.params.get("CallUUID"),
        call_id=str(claims.call_id),
    )
    return Response()
