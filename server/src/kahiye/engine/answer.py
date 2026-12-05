import asyncio
import time
from dataclasses import dataclass
from uuid import UUID

import structlog
from fastapi import Request, Response
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection
from structlog.typing import FilteringBoundLogger

from kahiye.callsetup import PrepareRefused, prepare_call
from kahiye.contracts import CallSetupInputs, Locale
from kahiye.core.db import DB_UNREACHABLE, fail_fast_tenant_tx, tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import ACTIVE_STATUSES, Call, CallSnapshot
from kahiye.core.models.tenancy import Tenant
from kahiye.core.settings import Settings
from kahiye.core.storage import StorageError, busy_wav_key
from kahiye.core.tokens import MEDIA_TTL_S, TokenExpired, TokenInvalid, callback_ttl_s, mint_token, verify_token
from kahiye.core.urls import voice_url
from kahiye.engine.deps import EngineDeps
from kahiye.engine.webhooks import ResolvedNumber, read_webhook, resolve_number
from kahiye.postcall import lock_tenant_admission, release_slot, reserve_slot
from kahiye.telephony.base import CarrierResponse, InboundCall, StreamOpts
from kahiye.telephony.creds import CarrierCredsError
from kahiye.tenants.settings import TenantSettings

PREPARE_CAP_S = 1.8
PLAY_TTL_S = 300
SUSPENDED_STATUSES = ("suspended", "frozen")
logger = structlog.get_logger()


class AnswerUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Admitted:
    call_id: UUID
    replica: str
    settings: TenantSettings


def xml(response: CarrierResponse) -> Response:
    return Response(response.body, media_type=response.media_type)


def stream(deps: EngineDeps, *, call_id: UUID, tenant_id: UUID, replica: str, max_duration_s: int) -> Response:
    settings, now = deps.settings, deps.clock().timestamp()
    ids = {"call_id": call_id, "tenant_id": tenant_id, "now": now}
    media = mint_token(settings, purpose="media", ttl_s=MEDIA_TTL_S, **ids)
    callback = mint_token(settings, purpose="callback", ttl_s=callback_ttl_s(max_duration_s), **ids)
    opts = StreamOpts(voice_url(settings, f"/plivo/stream-status/{callback}"), max_duration_s + 60)
    return xml(deps.adapter.stream_response(voice_url(settings, f"/ws/plivo/{replica}/{media}", websocket=True), opts))


def carrier_media_url(settings: Settings, *, tenant_id: UUID, call_id: UUID, locale: Locale, now: float) -> str | None:
    if settings.carrier_media_base_url is not None:
        token = mint_token(settings, call_id=call_id, tenant_id=tenant_id, purpose="play", ttl_s=PLAY_TTL_S, now=now)
        return f"{settings.carrier_media_base_url.rstrip('/')}/plivo/media/{token}"
    if settings.fallback_base_url is not None:
        return f"{settings.fallback_base_url.rstrip('/')}/{busy_wav_key(tenant_id, locale)}"
    return None


def busy(deps: EngineDeps, settings: TenantSettings, number: ResolvedNumber, call_id: UUID) -> Response:
    play = None
    if settings.fallback_locale is not None:
        now = deps.clock().timestamp()
        ids = {"tenant_id": number.tenant_id, "call_id": call_id, "locale": settings.fallback_locale, "now": now}
        play = carrier_media_url(deps.settings, **ids)
    return xml(deps.adapter.busy_response(settings.fallback_e164, number.e164, play))


async def replay(
    deps: EngineDeps, conn: AsyncConnection, number: ResolvedNumber, settings: TenantSettings, call: InboundCall
) -> Response:
    limits = CallSnapshot.compiled["policies"]["limits"]["max_duration_s"].as_integer()
    row = (
        await conn.execute(
            select(Call.id, Call.status, Call.engine_replica, limits.label("max_duration_s"))
            .outerjoin(CallSnapshot, CallSnapshot.call_id == Call.id)
            .where(Call.carrier_call_id == call.carrier_call_id)
        )
    ).one()
    logger.info("answer_replayed", carrier_call_id=call.carrier_call_id, status=row.status)
    if row.status == "answering" and row.engine_replica and row.max_duration_s:
        return stream(
            deps,
            call_id=row.id,
            tenant_id=number.tenant_id,
            replica=row.engine_replica,
            max_duration_s=row.max_duration_s,
        )
    if row.status == "rejected":
        return busy(deps, settings, number, row.id)
    if row.status == "routing":
        return Response(status_code=503)
    return xml(deps.adapter.hangup_response())


async def reject(
    deps: EngineDeps,
    conn: AsyncConnection,
    number: ResolvedNumber,
    settings: TenantSettings,
    call: InboundCall,
    reason: str,
) -> Response:
    call_id = new_id()
    inserted = await conn.scalar(
        insert(Call)
        .values(
            id=call_id,
            tenant_id=number.tenant_id,
            direction="inbound",
            status="rejected",
            ended_reason=reason,
            ended_at=func.now(),
            carrier_call_id=call.carrier_call_id,
            from_e164=call.from_e164,
            to_e164=number.e164,
            phone_number_id=number.phone_number_id,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "carrier_call_id"])
        .returning(Call.id)
    )
    if inserted is None:
        return await replay(deps, conn, number, settings, call)
    logger.info("answer_rejected", carrier_call_id=call.carrier_call_id, reason=reason)
    return busy(deps, settings, number, call_id)


async def admit(
    deps: EngineDeps, conn: AsyncConnection, number: ResolvedNumber, call: InboundCall
) -> Response | Admitted:
    tenant = (await conn.execute(select(Tenant.status, Tenant.settings))).one()
    settings = TenantSettings.model_validate(tenant.settings)
    if await conn.scalar(select(Call.id).where(Call.carrier_call_id == call.carrier_call_id)):
        return await replay(deps, conn, number, settings, call)
    if tenant.status in SUSPENDED_STATUSES:
        return await reject(deps, conn, number, settings, call, "tenant_suspended")
    await lock_tenant_admission(conn, number.tenant_id)
    limit = settings.limits.max_concurrent_calls
    active = select(func.count()).select_from(Call).where(Call.status.in_(ACTIVE_STATUSES))
    if limit is not None and (await conn.scalar(active) or 0) >= limit:
        return await reject(deps, conn, number, settings, call, "capacity")
    call_id = new_id()
    if (replica := await reserve_slot(conn, call_id, number.tenant_id, "inbound")) is None:
        return await reject(deps, conn, number, settings, call, "capacity")
    inserted = await conn.scalar(
        insert(Call)
        .values(
            id=call_id,
            tenant_id=number.tenant_id,
            direction="inbound",
            status="routing",
            carrier_call_id=call.carrier_call_id,
            from_e164=call.from_e164,
            to_e164=number.e164,
            phone_number_id=number.phone_number_id,
            engine_replica=replica,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "carrier_call_id"])
        .returning(Call.id)
    )
    if inserted is None:
        await release_slot(conn, call_id, "leak")
        return await replay(deps, conn, number, settings, call)
    return Admitted(call_id, replica, settings)


async def prepare_and_answer(
    deps: EngineDeps, number: ResolvedNumber, call: InboundCall, admitted: Admitted, started: float
) -> Response:
    inputs = CallSetupInputs(
        tenant_id=number.tenant_id,
        direction="inbound",
        phone_number_id=number.phone_number_id,
        from_e164=call.from_e164,
        to_e164=number.e164,
        carrier_call_id=call.carrier_call_id,
        call_id=admitted.call_id,
        now=deps.clock(),
        lookup_budget_ms=admitted.settings.limits.inbound_lookup_budget_ms,
        retries=0,
    )
    try:
        async with asyncio.timeout(PREPARE_CAP_S):
            prepared = await prepare_call(deps.db, inputs, env=deps.settings.env, dry_run=False, lookup=deps.lookup)
    except TimeoutError as err:
        raise AnswerUnavailable(f"prepare_call took longer than {PREPARE_CAP_S} s") from err
    compiled = prepared.compiled
    latency = {"answer_webhook_ms": round((time.monotonic() - started) * 1000)}
    if (lookup := prepared.decision.lookup) is not None and lookup.latency_ms is not None:
        latency["lookup_ms"] = lookup.latency_ms
    async with fail_fast_tenant_tx(deps.db, number.tenant_id) as conn:
        answered = await conn.scalar(
            update(Call)
            .where(Call.id == admitted.call_id, Call.status == "routing")
            .values(
                status="answering",
                answered_at=deps.clock(),
                agent_version_id=compiled.versions.agent_version_id,
                persona_version_id=compiled.versions.persona_version_id,
                contact_id=prepared.callee.contact_id,
                routing_trace=prepared.decision.model_dump(mode="json"),
                compliance_snapshot=prepared.compliance.model_dump(mode="json"),
                latency=latency,
            )
            .returning(Call.id)
        )
        if answered is None:
            logger.info("answer_overtaken", carrier_call_id=call.carrier_call_id)
            return xml(deps.adapter.hangup_response())
        await conn.execute(
            insert(CallSnapshot).values(
                call_id=admitted.call_id,
                tenant_id=number.tenant_id,
                compiled=compiled.model_dump(mode="json"),
                config_hash=prepared.config_hash,
                plan_schema_version=compiled.plan_schema_version,
            )
        )
    return stream(
        deps,
        call_id=admitted.call_id,
        tenant_id=number.tenant_id,
        replica=admitted.replica,
        max_duration_s=compiled.policies.limits.max_duration_s,
    )


async def answer_webhook(deps: EngineDeps, request: Request) -> Response:
    started = time.monotonic()
    req = await read_webhook(request, deps.settings)
    call = deps.adapter.parse_inbound(req)
    log: FilteringBoundLogger = logger.bind(carrier_call_id=call.carrier_call_id)
    if call.direction != "inbound" or call.to_e164 is None or not call.carrier_call_id:
        log.error("unknown_number", To=req.params.get("To"), direction=req.params.get("Direction"))
        return xml(deps.adapter.hangup_response())
    try:
        async with fail_fast_tenant_tx(deps.db, None) as conn:
            if (number := await resolve_number(conn, call.to_e164)) is None:
                log.error("unknown_number", To=call.to_e164, direction=call.direction)
                return xml(deps.adapter.hangup_response())
            creds = await deps.secrets.carrier_creds(conn, number.carrier_account_id)
            if not deps.adapter.verify_webhook(req, creds):
                log.warning("answer_signature_invalid", tenant_id=str(number.tenant_id))
                return Response(status_code=403)
            admitted = await admit(deps, conn, number, call)
        if isinstance(admitted, Response):
            return admitted
        return await prepare_and_answer(deps, number, call, admitted, started)
    except (AnswerUnavailable, PrepareRefused, CarrierCredsError) as err:
        log.error("answer_unavailable", error=str(err))
    except DB_UNREACHABLE as err:
        log.error("db_unreachable_answer", error=repr(err))
    return Response(status_code=503)


async def busy_media(deps: EngineDeps, token: str) -> Response:
    try:
        claims = verify_token(deps.settings, token, purpose="play", now=deps.clock().timestamp())
    except TokenExpired:
        return Response(status_code=410)
    except TokenInvalid:
        return Response(status_code=403)
    async with tenant_tx(deps.db, claims.tenant_id) as conn:
        found = await conn.scalar(select(Tenant.settings).where(Tenant.id == claims.tenant_id))
    locale = None if found is None else TenantSettings.model_validate(found).fallback_locale
    if locale is None:
        return Response(status_code=404)
    try:
        body = await asyncio.to_thread(deps.storage.get, "fallback", busy_wav_key(claims.tenant_id, locale))
    except StorageError:
        return Response(status_code=404)
    return Response(body, media_type="audio/wav")
