from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import structlog
from sqlalchemy import func, select, update
from starlette.websockets import WebSocket

from kahiye.contracts import CallTokenClaims, CompiledCall
from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call, CallEvent, CallSnapshot
from kahiye.core.tokens import TokenError, verify_token
from kahiye.core.urls import voice_url
from kahiye.engine.deps import EngineDeps
from kahiye.engine.media import CallMedia, PlivoMedia
from kahiye.engine.webhooks import call_creds
from kahiye.telephony.base import CarrierCreds, StreamStart, StreamStartError, WebhookRequest
from kahiye.telephony.creds import CarrierCredsError

START_TIMEOUT_S = 5.0
WS_SIGNED_SCHEME = "http"
SIGNED_SCHEMES = ("https", "wss", "http", "ws")
POLICY_VIOLATION = 1008
logger = structlog.get_logger()


@dataclass(frozen=True)
class ClaimedCall:
    call_id: UUID
    tenant_id: UUID
    carrier_call_id: str | None
    compiled: CompiledCall
    creds: CarrierCreds | None
    media_started_at: datetime
    answered_at: datetime
    answer_webhook_ms: int | None
    start: StreamStart | None
    event_seq: int = 0
    did_e164: str | None = None
    caller_e164: str | None = None


RunCall = Callable[[EngineDeps, CallMedia, ClaimedCall], Awaitable[None]]


def signed_matches(deps: EngineDeps, websocket: WebSocket, creds: CarrierCreds) -> list[str]:
    headers = dict(websocket.headers)
    rest = voice_url(deps.settings, websocket.url.path).split("://", 1)[1]
    return [
        scheme
        for scheme in SIGNED_SCHEMES
        if deps.adapter.verify_webhook(WebhookRequest("GET", f"{scheme}://{rest}", headers, {}), creds)
    ]


async def claim_media(deps: EngineDeps, claims: CallTokenClaims, start: StreamStart) -> ClaimedCall | None:
    async with tenant_tx(deps.db, claims.tenant_id) as conn:
        if (creds := await call_creds(deps, conn, claims.call_id)) is None:
            return None
        claimed = (
            await conn.execute(
                update(Call)
                .where(
                    Call.id == claims.call_id,
                    Call.carrier_call_id == start.call_id,
                    Call.media_started_at.is_(None),
                    Call.status == "answering",
                    Call.engine_replica == deps.settings.replica_id,
                )
                .values(media_started_at=func.now(), status="in_progress", heartbeat_at=func.now())
                .returning(
                    Call.media_started_at, Call.answered_at, Call.latency, Call.direction, Call.from_e164, Call.to_e164
                )
            )
        ).one_or_none()
        if claimed is None:
            return None
        events_before = (
            await conn.execute(
                select(func.coalesce(func.max(CallEvent.seq), 0)).where(CallEvent.call_id == claims.call_id)
            )
        ).scalar_one()
        compiled = CompiledCall.model_validate(
            await conn.scalar(select(CallSnapshot.compiled).where(CallSnapshot.call_id == claims.call_id))
        )
        if compiled.policies.recording:
            await conn.execute(update(Call).where(Call.id == claims.call_id).values(recording_status="recording"))
    return ClaimedCall(
        claims.call_id,
        claims.tenant_id,
        start.call_id,
        compiled,
        creds,
        claimed.media_started_at,
        claimed.answered_at,
        (claimed.latency or {}).get("answer_webhook_ms"),
        start,
        event_seq=events_before,
        did_e164=claimed.to_e164 if claimed.direction == "inbound" else claimed.from_e164,
        caller_e164=claimed.from_e164 if claimed.direction == "inbound" else claimed.to_e164,
    )


async def refuse(websocket: WebSocket, event: str, **fields: object) -> None:
    logger.warning(event, **fields)
    await websocket.close()


async def media_socket(deps: EngineDeps, websocket: WebSocket, replica: str, token: str, *, run_call: RunCall) -> None:
    settings = deps.settings
    if replica != settings.replica_id:
        return await refuse(websocket, "ws_wrong_replica", replica=replica)
    if deps.replica.state != "ready":
        return await refuse(websocket, "ws_replica_not_ready", state=deps.replica.state)
    try:
        claims = verify_token(settings, token, purpose="media", now=deps.clock().timestamp())
    except TokenError as err:
        return await refuse(websocket, "ws_token_refused", error=type(err).__name__)
    try:
        async with tenant_tx(deps.db, claims.tenant_id) as conn:
            creds = await call_creds(deps, conn, claims.call_id)
    except CarrierCredsError as err:
        return await refuse(websocket, "ws_creds_unavailable", call_id=str(claims.call_id), error=str(err))
    if creds is None:
        return await refuse(websocket, "ws_unknown_call", call_id=str(claims.call_id))
    matches = signed_matches(deps, websocket, creds)
    if WS_SIGNED_SCHEME not in matches:
        return await refuse(websocket, "ws_signature_invalid", call_id=str(claims.call_id), matches=matches)
    await websocket.accept()
    try:
        start = await deps.adapter.read_stream_start(websocket, timeout_s=START_TIMEOUT_S)
    except StreamStartError as err:
        logger.warning("ws_start_refused", call_id=str(claims.call_id), error=str(err))
        return await websocket.close(POLICY_VIOLATION)
    if (claimed := await claim_media(deps, claims, start)) is None:
        logger.warning("ws_claim_refused", call_id=str(claims.call_id), carrier_call_id=start.call_id)
        return await websocket.close(POLICY_VIOLATION)
    compiled = claimed.compiled
    context = {
        "tenant_id": str(claimed.tenant_id),
        "call_id": str(claimed.call_id),
        "carrier_call_id": claimed.carrier_call_id,
        "agent_version_id": str(compiled.versions.agent_version_id),
        "replica": replica,
    }
    with structlog.contextvars.bound_contextvars(**context):
        logger.info("media_claimed", stream_id=start.stream_id)
        keys = [text.audio_key for texts in compiled.fixed_texts.values() for text in texts.values() if text.audio_key]
        await deps.audio.prefetch(keys)
        await run_call(deps, PlivoMedia(websocket, start), claimed)
