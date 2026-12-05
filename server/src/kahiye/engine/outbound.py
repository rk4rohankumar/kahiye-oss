import time

import structlog
from fastapi import Request, Response
from sqlalchemy import func, select, update

from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call, CallSnapshot
from kahiye.core.tokens import TokenExpired, TokenInvalid, verify_token
from kahiye.engine.answer import stream, xml
from kahiye.engine.deps import EngineDeps
from kahiye.engine.webhooks import call_creds, read_webhook
from kahiye.outbound.outcomes import OUTBOUND_OPEN
from kahiye.postcall import reserve_slot

logger = structlog.get_logger()


async def outbound_answer(deps: EngineDeps, request: Request, token: str) -> Response:
    started = time.monotonic()
    req = await read_webhook(request, deps.settings)
    try:
        claims = verify_token(deps.settings, token, purpose="callback", now=deps.clock().timestamp())
    except TokenExpired:
        return Response(status_code=410)
    except TokenInvalid:
        return Response(status_code=403)
    call = deps.adapter.parse_inbound(req)
    log = logger.bind(call_id=str(claims.call_id), carrier_call_id=call.carrier_call_id)
    async with tenant_tx(deps.db, claims.tenant_id) as conn:
        creds = await call_creds(deps, conn, claims.call_id)
        if creds is None or not deps.adapter.verify_webhook(req, creds):
            log.warning("answer_signature_invalid")
            return Response(status_code=403)
        limits = CallSnapshot.compiled["policies"]["limits"]["max_duration_s"].as_integer()
        open_row = await conn.scalar(
            select(limits)
            .select_from(Call)
            .join(CallSnapshot, CallSnapshot.call_id == Call.id)
            .where(Call.id == claims.call_id, Call.carrier_call_id.is_(None), Call.status.in_(OUTBOUND_OPEN))
            .with_for_update(of=Call)
        )
        if open_row is None:
            log.info("answer_replayed")
            return xml(deps.adapter.hangup_response())
        if (replica := await reserve_slot(conn, claims.call_id, claims.tenant_id, "outbound")) is None:
            log.error("answer_without_slot")
            return xml(deps.adapter.hangup_response())
        await conn.execute(
            update(Call)
            .where(Call.id == claims.call_id)
            .values(
                carrier_call_id=call.carrier_call_id,
                answered_at=deps.clock(),
                status="answering",
                engine_replica=replica,
                carrier_request_id=func.coalesce(Call.carrier_request_id, req.params.get("RequestUUID") or None),
                latency={"answer_webhook_ms": round((time.monotonic() - started) * 1000)},
            )
        )
    log.info("outbound_answered", replica=replica)
    return stream(deps, call_id=claims.call_id, tenant_id=claims.tenant_id, replica=replica, max_duration_s=open_row)
