import asyncio
import re
import time
from datetime import datetime

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from kahiye.contracts import CallTokenClaims, CompiledCall
from kahiye.contracts.webrtc import IcePatch, WebRTCOffer
from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call, CallEvent, CallSnapshot
from kahiye.core.settings import Settings
from kahiye.core.tokens import TokenError, verify_token
from kahiye.engine.deps import EngineDeps
from kahiye.engine.media import PeerLimitReached, WebRTCMedia, WebRTCMeter
from kahiye.engine.socket import ClaimedCall, RunCall

AUDIO_LINE = re.compile(r"^m=audio ", re.MULTILINE)
CAPACITY_RETRY_S = 5
MAX_BODY_BYTES = 64 * 1024
logger = structlog.get_logger()


def refusal(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"code": code, "message": message}, status_code=status, headers=headers)


async def claim_browser_call(
    deps: EngineDeps, claims: CallTokenClaims, *, offered_at: datetime, answer_ms: int
) -> tuple[ClaimedCall, bool] | None:
    async with tenant_tx(deps.db, claims.tenant_id) as conn:
        claimed = (
            await conn.execute(
                update(Call)
                .where(
                    Call.id == claims.call_id,
                    Call.direction == "web",
                    Call.status == "answering",
                    Call.media_started_at.is_(None),
                    Call.engine_replica == deps.settings.replica_id,
                )
                .values(
                    status="in_progress",
                    media_started_at=func.now(),
                    heartbeat_at=func.now(),
                    answered_at=offered_at,
                    latency=func.coalesce(Call.latency, literal({}, JSONB)).op("||")(
                        literal({"webrtc_answer_ms": answer_ms}, JSONB)
                    ),
                )
                .returning(Call.media_started_at, Call.request)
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
    call = ClaimedCall(
        claims.call_id,
        claims.tenant_id,
        None,
        compiled,
        None,
        claimed.media_started_at,
        offered_at,
        0,
        None,
        event_seq=events_before,
    )
    return call, bool((claimed.request or {}).get("narrowband", True))


def checked_token(deps: EngineDeps, replica: str, token: str) -> tuple[CallTokenClaims, bool] | JSONResponse:
    """Replica and token MAC/purpose, checked before any body is read; returns the claims and whether they expired."""
    if replica != deps.settings.replica_id:
        return refusal(403, "wrong_replica", "this offer belongs to another engine replica")
    now = deps.clock().timestamp()
    try:
        claims = verify_token(deps.settings, token, purpose="test", now=now, allow_expired=True)
    except TokenError:
        return refusal(403, "token_invalid", "the test call token is not valid")
    return claims, claims.exp <= now


def expired() -> JSONResponse:
    return refusal(410, "token_expired", "the test call expired; start a new one")


def admitted(deps: EngineDeps, claims: CallTokenClaims, is_expired: bool, pc_id: str | None) -> JSONResponse | None:
    """A fresh offer needs a ready replica and a live token; an expired token still renegotiates or trickles for a
    peer already bound to its call (ICE recovery), even while the replica drains."""
    if pc_id is None:
        if deps.replica.state != "ready":
            return refusal(403, "replica_not_ready", "this engine replica is not taking calls")
        return expired() if is_expired else None
    if is_expired and deps.peers.call_of(pc_id) != claims.call_id:
        return expired()
    return None


async def capped_body(request: Request) -> bytes | None:
    length = request.headers.get("content-length")
    if length is not None and length.isdigit() and int(length) > MAX_BODY_BYTES:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            return None
    return bytes(body)


def too_large() -> JSONResponse:
    return refusal(413, "body_too_large", "the request body is too large")


async def claimable(deps: EngineDeps, claims: CallTokenClaims) -> bool:
    async with tenant_tx(deps.db, claims.tenant_id) as conn:
        found = await conn.scalar(
            select(Call.id).where(
                Call.id == claims.call_id,
                Call.direction == "web",
                Call.status == "answering",
                Call.media_started_at.is_(None),
                Call.engine_replica == deps.settings.replica_id,
            )
        )
    return found is not None


def has_audio(offer: WebRTCOffer) -> bool:
    return AUDIO_LINE.search(offer.sdp) is not None


async def webrtc_offer(deps: EngineDeps, request: Request, replica: str, token: str, *, run_call: RunCall) -> Response:
    received, offered_at = time.monotonic(), deps.clock()
    checked = checked_token(deps, replica, token)
    if isinstance(checked, JSONResponse):
        return checked
    claims, is_expired = checked
    if (body := await capped_body(request)) is None:
        return too_large()
    try:
        offer = WebRTCOffer.model_validate_json(body)
    except ValidationError:
        return refusal(422, "validation_failed", "the request body is not a valid offer")
    if (refused := admitted(deps, claims, is_expired, offer.pc_id)) is not None:
        return refused
    if not has_audio(offer):
        return refusal(422, "validation_failed", "the offer has no audio")
    if offer.pc_id is not None:
        if deps.peers.call_of(offer.pc_id) != claims.call_id:
            return refusal(404, "peer_not_found", "no such peer for this call")
        try:
            return JSONResponse(await deps.peers.renegotiate(offer))
        except ValueError:
            return refusal(422, "validation_failed", "the offer could not be answered")
        except Exception:
            logger.info("webrtc_renegotiate_failed", call_id=str(claims.call_id), exc_info=True)
            return refusal(404, "peer_not_found", "no such peer for this call")
    if not await claimable(deps, claims):
        return refusal(409, "already_claimed", "this test call has already started")
    try:
        connection, answer = await deps.peers.open(
            offer, call_id=claims.call_id, ice_servers=deps.settings.ice_server_urls()
        )
    except PeerLimitReached:
        return refusal(
            503, "capacity", "this engine replica is full; try again", {"Retry-After": str(CAPACITY_RETRY_S)}
        )
    except ValueError:
        return refusal(422, "validation_failed", "the offer could not be answered")
    answer_ms = round((time.monotonic() - received) * 1000)
    try:
        result = await claim_browser_call(deps, claims, offered_at=offered_at, answer_ms=answer_ms)
    except Exception:
        await deps.peers.close(connection.pc_id)
        logger.exception("webrtc_claim_failed", call_id=str(claims.call_id), replica=replica)
        return refusal(503, "claim_failed", "the test call could not start; try again")
    except BaseException:
        await deps.peers.close(connection.pc_id)
        raise
    if result is None:
        await deps.peers.close(connection.pc_id)
        logger.warning("webrtc_claim_refused", call_id=str(claims.call_id), replica=replica)
        return refusal(409, "already_claimed", "this test call has already started")
    claimed, narrowband = result
    context = {
        "tenant_id": str(claimed.tenant_id),
        "call_id": str(claimed.call_id),
        "replica": replica,
        "direction": "web",
    }
    with structlog.contextvars.bound_contextvars(**context):
        logger.info("webrtc_offer_answered", answer_ms=answer_ms, narrowband=narrowband)
        media = WebRTCMedia(connection, narrowband, WebRTCMeter())
        task = asyncio.create_task(run_browser_call(deps, media, claimed, run_call))
    deps.background.add(task)
    task.add_done_callback(deps.background.discard)
    return JSONResponse(answer)


async def run_browser_call(deps: EngineDeps, media: WebRTCMedia, claimed: ClaimedCall, run_call: RunCall) -> None:
    compiled = claimed.compiled
    try:
        keys = [text.audio_key for texts in compiled.fixed_texts.values() for text in texts.values() if text.audio_key]
        await deps.audio.prefetch(keys)
        await run_call(deps, media, claimed)
    except Exception:
        logger.exception("webrtc_call_crashed")
    finally:
        await deps.peers.close(media.connection.pc_id)


async def webrtc_patch(deps: EngineDeps, request: Request, replica: str, token: str) -> Response:
    checked = checked_token(deps, replica, token)
    if isinstance(checked, JSONResponse):
        return checked
    claims, is_expired = checked
    if (body := await capped_body(request)) is None:
        return too_large()
    try:
        patch = IcePatch.model_validate_json(body)
    except ValidationError:
        return refusal(422, "validation_failed", "the request body is not a valid candidate patch")
    if is_expired and deps.peers.call_of(patch.pc_id) != claims.call_id:
        return expired()
    if deps.peers.call_of(patch.pc_id) != claims.call_id:
        return refusal(404, "peer_not_found", "no such peer for this call")
    try:
        await deps.peers.add_candidates(patch)
    except ValueError:
        return refusal(422, "validation_failed", "a candidate is malformed")
    except Exception:
        logger.info("webrtc_patch_failed", call_id=str(claims.call_id), exc_info=True)
        return refusal(404, "peer_not_found", "no such peer for this call")
    return Response(status_code=204)


class WebRTCCors:
    """CORS for browser signalling only: every other engine path stays without CORS headers."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.cors = CORSMiddleware(
            app,
            allow_origins=[settings.app_origin.rstrip("/")],
            allow_methods=["POST", "PATCH"],
            allow_headers=["content-type"],
            allow_credentials=False,
            max_age=600,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith("/webrtc/"):
            await self.cors(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def install_webrtc_cors(app: FastAPI, settings: Settings) -> None:
    app.add_middleware(WebRTCCors, settings=settings)
