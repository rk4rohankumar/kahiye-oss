import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

import procrastinate
import structlog
from sqlalchemy import exists, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection
from structlog.typing import FilteringBoundLogger

from kahiye.callsetup import PrepareRefused, ReplayingLookup, prepare_call
from kahiye.compliance import NO_SLOT_DELAY, A2pFacts, GateInputs, check_outbound
from kahiye.contracts import CallRequest, CallSetupInputs, ComplianceSnapshot, HoursWindow, PreparedCall, Purpose
from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call, CallSnapshot
from kahiye.core.models.telephony import A2pDeclaration, CallingPolicy, DncEntry, PhoneNumber
from kahiye.core.models.tenancy import Tenant
from kahiye.core.phone import phone_hmac
from kahiye.core.platform_settings import PlatformSettings, load_platform_settings
from kahiye.core.settings import SettingsError
from kahiye.core.tokens import callback_ttl_s, mint_token
from kahiye.core.urls import voice_url
from kahiye.jobs import defer
from kahiye.jobs.deps import JobDeps
from kahiye.outbound.outcomes import block_call, fail_call, requeue_after_concurrency, reschedule_call
from kahiye.postcall import reserve_slot
from kahiye.telephony.base import (
    AmbiguousPlacementError,
    CarrierAdapter,
    CarrierConcurrencyError,
    CarrierCreds,
    DefinitePlacementError,
    OutboundPlacement,
    PlacedCall,
)
from kahiye.telephony.creds import CarrierCredsError

RING_TIMEOUT_S = 30
LOOKUP_BUDGET_MS = 5000
LOOKUP_RETRIES = 2
PLACE_RETRY_S = (0.5, 1.0, 2.0)
DialResult = Literal["skipped", "blocked", "rescheduled", "failed", "placed", "dialing_unknown", "requeued"]
logger = structlog.get_logger()


@dataclass(frozen=True)
class DialFacts:
    inputs: CallSetupInputs
    caller_e164: str
    callee_e164: str
    creds: CarrierCreds
    tenant_status: str
    timezone: str
    tenant_dnc: bool
    platform_dnc: bool
    platform: PlatformSettings
    a2p: A2pFacts | None
    windows: dict[str, tuple[HoursWindow, ...]]

    def gate(self, purpose: Purpose) -> GateInputs:
        return GateInputs(
            tenant_status=self.tenant_status,
            purpose=purpose,
            caller_e164=self.caller_e164,
            tenant_dnc=self.tenant_dnc,
            platform_dnc=self.platform_dnc,
            platform_dnc_enabled=self.platform.platform_dnc_enabled,
            a2p=self.a2p,
            a2p_enforce_from=self.platform.a2p_enforce_from,
            windows=self.windows.get(purpose) or None,
            timezone=self.timezone,
        )


async def defer_dial(jobs: procrastinate.App, *, call_id: UUID, tenant_id: UUID) -> None:
    await defer(jobs, "dial", queueing_lock=f"dial:{call_id}", call_id=str(call_id), tenant_id=str(tenant_id))


def _due(status: str, not_before: datetime | None, now: datetime) -> bool:
    return status == "queued" and (not_before is None or not_before <= now)


async def load_facts(deps: JobDeps, conn: AsyncConnection, call_id: UUID, now: datetime) -> DialFacts | None:
    row = (
        await conn.execute(
            select(
                Call.tenant_id,
                Call.status,
                Call.not_before,
                Call.request,
                Call.is_test,
                Call.from_e164,
                Call.to_e164,
                Call.phone_number_id,
                PhoneNumber.carrier_account_id,
                Tenant.status.label("tenant_status"),
                Tenant.timezone,
                A2pDeclaration.status.label("a2p_status"),
                A2pDeclaration.purposes,
                A2pDeclaration.cli_ranges,
            )
            .join(PhoneNumber, PhoneNumber.id == Call.phone_number_id)
            .join(Tenant, Tenant.id == Call.tenant_id)
            .outerjoin(A2pDeclaration, A2pDeclaration.id == PhoneNumber.a2p_declaration_id)
            .where(Call.id == call_id)
        )
    ).one_or_none()
    if row is None or not _due(row.status, row.not_before, now):
        return None
    if (key := deps.settings.phone_hmac_key) is None:
        raise SettingsError(["KAHIYE_PHONE_HMAC_KEY"])
    digest = phone_hmac(key, row.to_e164)
    windows: dict[str, tuple[HoursWindow, ...]] = {}
    for purpose, stored in await conn.execute(select(CallingPolicy.purpose, CallingPolicy.windows)):
        windows[purpose] = windows.get(purpose, ()) + tuple(HoursWindow.model_validate(w) for w in stored)
    inputs = CallSetupInputs(
        tenant_id=row.tenant_id,
        direction="outbound",
        phone_number_id=row.phone_number_id,
        from_e164=row.from_e164,
        to_e164=row.to_e164,
        call_id=call_id,
        request=None if row.request is None else CallRequest.model_validate(row.request),
        is_test=row.is_test,
        now=now,
        lookup_budget_ms=LOOKUP_BUDGET_MS,
        retries=LOOKUP_RETRIES,
    )
    return DialFacts(
        inputs=inputs,
        caller_e164=row.from_e164,
        callee_e164=row.to_e164,
        creds=await deps.secrets.carrier_creds(conn, row.carrier_account_id),
        tenant_status=row.tenant_status,
        timezone=row.timezone,
        tenant_dnc=bool(await conn.scalar(select(exists().where(DncEntry.phone_hmac == digest)))),
        platform_dnc=bool(await conn.scalar(text("select platform.is_platform_dnc(:digest)"), {"digest": digest})),
        platform=await load_platform_settings(conn),
        a2p=None if row.a2p_status is None else A2pFacts(row.a2p_status, tuple(row.purposes), tuple(row.cli_ranges)),
        windows=windows,
    )


async def pin(
    deps: JobDeps, *, call_id: UUID, tenant_id: UUID, prepared: PreparedCall, snapshot: ComplianceSnapshot
) -> Literal["skipped", "rescheduled", "dialing"]:
    async with tenant_tx(deps.db, tenant_id) as conn:
        row = (
            await conn.execute(select(Call.status, Call.not_before).where(Call.id == call_id).with_for_update())
        ).one()
        if not _due(row.status, row.not_before, deps.clock()):
            return "skipped"
        if (replica := await reserve_slot(conn, call_id, tenant_id, "outbound")) is None:
            no_slot = snapshot.model_copy(update={"outcome": "rescheduled", "reason_code": "no_engine_slot"})
            not_before = deps.clock() + NO_SLOT_DELAY
            await reschedule_call(conn, call_id=call_id, not_before=not_before, snapshot=no_slot)
            return "rescheduled"
        compiled = prepared.compiled
        stored = {
            "compiled": compiled.model_dump(mode="json"),
            "config_hash": prepared.config_hash,
            "plan_schema_version": compiled.plan_schema_version,
        }
        await conn.execute(
            insert(CallSnapshot)
            .values(call_id=call_id, tenant_id=tenant_id, **stored)
            .on_conflict_do_update(index_elements=["call_id"], set_=stored)
        )
        await conn.execute(
            update(Call)
            .where(Call.id == call_id)
            .values(
                status="dialing",
                agent_version_id=compiled.versions.agent_version_id,
                persona_version_id=compiled.versions.persona_version_id,
                contact_id=prepared.callee.contact_id,
                routing_trace=prepared.decision.model_dump(mode="json"),
                compliance_snapshot=snapshot.model_dump(mode="json"),
                engine_replica=replica,
            )
        )
    return "dialing"


async def send(
    adapter: CarrierAdapter, creds: CarrierCreds, placement: OutboundPlacement, log: FilteringBoundLogger
) -> PlacedCall:
    for wait in PLACE_RETRY_S:
        try:
            return await adapter.place_call(creds, placement)
        except DefinitePlacementError as err:
            log.warning("placement_retry", error=str(err), wait_s=wait)
            await asyncio.sleep(wait)
    return await adapter.place_call(creds, placement)


async def place(
    deps: JobDeps,
    adapter: CarrierAdapter,
    creds: CarrierCreds,
    *,
    call_id: UUID,
    tenant_id: UUID,
    placement: OutboundPlacement,
) -> DialResult:
    log = logger.bind(call_id=str(call_id), tenant_id=str(tenant_id))
    sent = deps.clock()
    try:
        placed = await send(adapter, creds, placement, log)
    except DefinitePlacementError as err:
        log.error("placement_failed", error=str(err))
        async with tenant_tx(deps.db, tenant_id) as conn:
            await fail_call(
                conn,
                call_id=call_id,
                tenant_id=tenant_id,
                from_statuses=("dialing",),
                event="placement_failed",
                error=str(err),
                now=deps.clock(),
            )
        return "failed"
    except AmbiguousPlacementError as err:
        log.error("placement_ambiguous", error=str(err))
        async with tenant_tx(deps.db, tenant_id) as conn:
            await conn.execute(
                update(Call)
                .where(Call.id == call_id, Call.status == "dialing")
                .values(status="dialing_unknown", placed_at=func.coalesce(Call.placed_at, sent))
            )
        return "dialing_unknown"
    except CarrierConcurrencyError as err:
        async with tenant_tx(deps.db, tenant_id) as conn:
            result = await requeue_after_concurrency(conn, call_id=call_id, tenant_id=tenant_id, now=deps.clock())
        log.warning("carrier_concurrency_rejected", error=str(err), result=result)
        return result
    async with tenant_tx(deps.db, tenant_id) as conn:
        await conn.execute(
            update(Call)
            .where(Call.id == call_id, Call.status != "queued")
            .values(carrier_request_id=placed.request_uuid, placed_at=func.coalesce(Call.placed_at, sent))
        )
    log.info("call_placed", request_uuid=placed.request_uuid, response_keys=list(placed.response_keys))
    return "placed"


async def dial_call(deps: JobDeps, adapter: CarrierAdapter, *, call_id: UUID, tenant_id: UUID) -> DialResult:
    log = logger.bind(call_id=str(call_id), tenant_id=str(tenant_id))
    now = deps.clock()
    try:
        async with tenant_tx(deps.db, tenant_id) as conn:
            facts = await load_facts(deps, conn, call_id, now)
        if facts is None:
            log.info("dial_skipped")
            return "skipped"
        # A dry run first: contacts are written only once the gate allows the dial (§6.3 step 2). The persisted
        # prepare replays the same lookup answer.
        lookup = ReplayingLookup(deps.lookup)
        trial = await prepare_call(deps.db, facts.inputs, env=deps.settings.env, dry_run=True, lookup=lookup)
        gate = check_outbound(facts.gate(trial.compliance.purpose), now)
        if gate.outcome == "allowed":
            prepared = await prepare_call(deps.db, facts.inputs, env=deps.settings.env, dry_run=False, lookup=lookup)
            gate = check_outbound(facts.gate(prepared.compliance.purpose), now)
        else:
            prepared = trial
    except (PrepareRefused, CarrierCredsError) as err:
        log.error("dial_refused", error=str(err))
        async with tenant_tx(deps.db, tenant_id) as conn:
            failed = await fail_call(
                conn,
                call_id=call_id,
                tenant_id=tenant_id,
                from_statuses=("queued",),
                event="placement_failed",
                error=str(err),
                now=now,
            )
        return "failed" if failed else "skipped"
    snapshot = prepared.compliance.model_copy(
        update={"outcome": gate.outcome, "reason_code": gate.reason_code, "warnings": list(gate.warnings)}
    )
    log.info("dial_gated", outcome=gate.outcome, reason_code=gate.reason_code, warnings=list(gate.warnings))
    if gate.outcome != "allowed":
        async with tenant_tx(deps.db, tenant_id) as conn:
            if gate.outcome == "blocked":
                won = await block_call(conn, call_id=call_id, tenant_id=tenant_id, snapshot=snapshot, now=now)
            else:
                not_before = gate.not_before or now
                won = await reschedule_call(conn, call_id=call_id, not_before=not_before, snapshot=snapshot)
        return gate.outcome if won else "skipped"
    if (
        pinned := await pin(deps, call_id=call_id, tenant_id=tenant_id, prepared=prepared, snapshot=snapshot)
    ) != "dialing":
        return pinned
    max_duration_s = prepared.compiled.policies.limits.max_duration_s
    token = mint_token(
        deps.settings,
        call_id=call_id,
        tenant_id=tenant_id,
        purpose="callback",
        ttl_s=callback_ttl_s(max_duration_s),
        now=deps.clock().timestamp(),
    )
    placement = OutboundPlacement(
        from_e164=facts.caller_e164,
        to_e164=facts.callee_e164,
        answer_url=voice_url(deps.settings, f"/plivo/answer/outbound/{token}"),
        hangup_url=voice_url(deps.settings, f"/plivo/hangup/{token}"),
        ring_timeout_s=RING_TIMEOUT_S,
        time_limit_s=max_duration_s + 60,
    )
    return await place(deps, adapter, facts.creds, call_id=call_id, tenant_id=tenant_id, placement=placement)
