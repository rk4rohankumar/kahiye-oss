from collections.abc import Awaitable
from dataclasses import asdict, dataclass
from datetime import timedelta
from uuid import UUID

import httpx
import procrastinate
import structlog
from sqlalchemy import case, func, select, text, update

from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call
from kahiye.core.models.telephony import PhoneNumber
from kahiye.jobs import app
from kahiye.jobs.deps import JobDeps
from kahiye.outbound import dial as outbound
from kahiye.outbound.outcomes import OUTBOUND_OPEN, fail_call, mark_not_connected
from kahiye.postcall import defer_postcall, finalise_call, record_carrier_error, release_slot
from kahiye.telephony.base import CarrierAdapter, CarrierCallState, CarrierCreds
from kahiye.telephony.creds import CarrierCredsError
from kahiye.telephony.plivo.adapter import CAUSE_DETAIL, PlivoAdapter
from kahiye.telephony.plivo.applications import PlivoApiError

RECONCILER_STATUSES = ("active", "suspended", "frozen")
TERMINAL_STATUSES = ("blocked", "ended", "not_connected", "failed", "rejected")
UNCLAIMED_STATUSES = ("routing", "answering")
POSTCALL_REDEFER_AFTER = timedelta(minutes=2)
LOST_AFTER = timedelta(seconds=90)
UNCLAIMED_AFTER = timedelta(seconds=120)
WEB_UNCLAIMED_AFTER = timedelta(seconds=330)
CDR_MIN_AGE = timedelta(minutes=5)
CDR_MAX_AGE = timedelta(hours=24)
CDR_LOOKUPS_PER_TENANT = 20
DIAL_REDEFER_AFTER = timedelta(seconds=60)
DIALING_RESOLVE_AFTER = timedelta(minutes=2)
DIALING_LOOKUPS_PER_TENANT = 20
DIALING_GIVE_UP_AFTER = timedelta(hours=24)
CARRIER_ERRORS = (httpx.HTTPError, PlivoApiError)
LOOKUP_ERRORS = (*CARRIER_ERRORS, ValueError)
OPEN_SLOTS = text(
    "SELECT s.call_id, s.direction, c.status, c.media_started_at IS NULL AS unclaimed, now() - s.reserved_at AS held"
    " FROM platform.open_engine_slots() s LEFT JOIN app.calls c ON c.id = s.call_id WHERE s.tenant_id = :tenant_id"
)
logger = structlog.get_logger()


@dataclass
class ReconcileReport:
    lost: int = 0
    leaked: int = 0
    unclaimed: int = 0
    redeferred: int = 0
    cdr_filled: int = 0
    dials_redeferred: int = 0
    dialing_resolved: int = 0


async def end_lost_calls(deps: JobDeps, tenant_id: UUID) -> int:
    async with tenant_tx(deps.db, tenant_id) as conn:
        lost_after = case((Call.direction == "web", WEB_UNCLAIMED_AFTER), else_=LOST_AFTER)
        stale = func.coalesce(Call.answered_at, Call.created_at) < func.now() - lost_after
        query = select(Call.id).where(Call.status.in_(UNCLAIMED_STATUSES), Call.media_started_at.is_(None), stale)
        call_ids = (await conn.scalars(query)).all()
    lost = 0
    for call_id in call_ids:
        async with tenant_tx(deps.db, tenant_id) as conn:
            won = await finalise_call(
                conn, call_id=call_id, ended_reason="lost", source="reconciler", from_statuses=UNCLAIMED_STATUSES
            )
            if won:
                await release_slot(conn, call_id, "unclaimed")
        if won:
            await defer_postcall(deps.jobs, call_id=call_id, tenant_id=tenant_id)
            lost += 1
    return lost


async def release_open_slots(deps: JobDeps, tenant_id: UUID) -> tuple[int, int]:
    leaked = unclaimed = 0
    async with tenant_tx(deps.db, tenant_id) as conn:
        for slot in await conn.execute(OPEN_SLOTS, {"tenant_id": tenant_id}):
            unclaimed_after = WEB_UNCLAIMED_AFTER if slot.direction == "web" else UNCLAIMED_AFTER
            if slot.status is None or slot.status in TERMINAL_STATUSES:
                await release_slot(conn, slot.call_id, "leak")
                leaked += 1
            elif slot.unclaimed and slot.held > unclaimed_after:
                await release_slot(conn, slot.call_id, "unclaimed")
                unclaimed += 1
    return leaked, unclaimed


async def redefer_postcall(deps: JobDeps, tenant_id: UUID) -> int:
    async with tenant_tx(deps.db, tenant_id) as conn:
        stuck = Call.ended_at < func.now() - POSTCALL_REDEFER_AFTER
        call_ids = (await conn.scalars(select(Call.id).where(Call.post_call_status == "pending", stuck))).all()
    for call_id in call_ids:
        await defer_postcall(deps.jobs, call_id=call_id, tenant_id=tenant_id)
    return len(call_ids)


async def cdr_candidates(deps: JobDeps, tenant_id: UUID) -> list[tuple[UUID, str, CarrierCreds]]:
    query = (
        select(Call.id, Call.carrier_call_id, PhoneNumber.carrier_account_id)
        .join(PhoneNumber, PhoneNumber.id == Call.phone_number_id)
        .where(
            Call.carrier_call_id.is_not(None),
            Call.carrier_call_id != "",
            Call.carrier_ended_at.is_(None),
            Call.status.in_(("ended", "rejected")),
            Call.ended_at.between(func.now() - CDR_MAX_AGE, func.now() - CDR_MIN_AGE),
        )
        .order_by(Call.ended_at)
        .limit(CDR_LOOKUPS_PER_TENANT)
    )
    async with tenant_tx(deps.db, tenant_id) as conn:
        rows = (await conn.execute(query)).all()
        return [
            (row.id, row.carrier_call_id, await deps.secrets.carrier_creds(conn, row.carrier_account_id))
            for row in rows
        ]


async def fill_from_cdrs(deps: JobDeps, adapter: CarrierAdapter, tenant_id: UUID) -> int:
    try:
        candidates = await cdr_candidates(deps, tenant_id)
    except CarrierCredsError as err:
        logger.error("reconciler_creds_failed", tenant_id=str(tenant_id), error=str(err))
        return 0
    ended: list[tuple[UUID, CarrierCallState]] = []
    for call_id, carrier_call_id, creds in candidates:
        try:
            state = await adapter.lookup_call(creds, carrier_call_id)
        except LOOKUP_ERRORS as err:
            logger.warning("reconciler_cdr_lookup_failed", carrier_call_id=carrier_call_id, error=repr(err))
            continue
        if state.status == "ended":
            ended.append((call_id, state))
    if not ended:
        return 0
    async with tenant_tx(deps.db, tenant_id) as conn:
        for call_id, state in ended:
            code = state.cause_code
            detail = CAUSE_DETAIL.get(code) if code else None
            reclassified = case((Call.ended_reason == "callee_hangup", "carrier_error"), else_=Call.ended_reason)
            filled = await conn.execute(
                update(Call)
                .where(Call.id == call_id, Call.carrier_ended_at.is_(None))
                .values(
                    billable_seconds=state.billable_seconds,
                    carrier_cause_code=code,
                    carrier_ended_at=state.ended_at,
                    ended_reason=reclassified if detail else Call.ended_reason,
                )
                .returning(Call.ended_reason)
            )
            if detail and filled.scalar_one_or_none() == "carrier_error":
                logger.info("ended_reason_reclassified", call_id=str(call_id), code=code, detail=detail)
                await record_carrier_error(conn, call_id, tenant_id, code=code, detail=detail)
    return len(ended)


async def redefer_dials(deps: JobDeps, tenant_id: UUID) -> int:
    async with tenant_tx(deps.db, tenant_id) as conn:
        due = func.coalesce(Call.not_before, Call.requested_at) <= func.now() - DIAL_REDEFER_AFTER
        call_ids = (await conn.scalars(select(Call.id).where(Call.status == "queued", due))).all()
    for call_id in call_ids:
        await outbound.defer_dial(deps.jobs, call_id=call_id, tenant_id=tenant_id)
    return len(call_ids)


async def dialing_candidates(deps: JobDeps, tenant_id: UUID) -> list[tuple[UUID, str | None, CarrierCreds]]:
    placed = func.coalesce(Call.placed_at, Call.updated_at)
    query = (
        select(Call.id, Call.carrier_request_id, PhoneNumber.carrier_account_id)
        .join(PhoneNumber, PhoneNumber.id == Call.phone_number_id)
        .where(Call.status.in_(OUTBOUND_OPEN), placed < func.now() - DIALING_RESOLVE_AFTER)
        .order_by(placed)
        .limit(DIALING_LOOKUPS_PER_TENANT)
    )
    async with tenant_tx(deps.db, tenant_id) as conn:
        rows = (await conn.execute(query)).all()
        return [
            (row.id, row.carrier_request_id, await deps.secrets.carrier_creds(conn, row.carrier_account_id))
            for row in rows
        ]


async def abandon_dialing(deps: JobDeps, tenant_id: UUID) -> int:
    stuck = func.coalesce(Call.placed_at, Call.updated_at) < func.now() - DIALING_GIVE_UP_AFTER
    abandoned = 0
    async with tenant_tx(deps.db, tenant_id) as conn:
        for call_id in (await conn.scalars(select(Call.id).where(Call.status.in_(OUTBOUND_OPEN), stuck))).all():
            abandoned += await fail_call(
                conn,
                call_id=call_id,
                tenant_id=tenant_id,
                from_statuses=OUTBOUND_OPEN,
                event="placement_unresolved",
                error="carrier lookup kept failing",
                now=deps.clock(),
            )
    return abandoned


async def resolve_dialing(deps: JobDeps, adapter: CarrierAdapter, tenant_id: UUID) -> int:
    resolved = await abandon_dialing(deps, tenant_id)
    try:
        candidates = await dialing_candidates(deps, tenant_id)
    except CarrierCredsError as err:
        logger.error("reconciler_creds_failed", tenant_id=str(tenant_id), error=str(err))
        return resolved
    for call_id, request_uuid, creds in candidates:
        state = None
        if request_uuid:
            try:
                state = await adapter.lookup_call(creds, request_uuid)
            except LOOKUP_ERRORS as err:
                logger.warning("reconciler_dialing_lookup_failed", carrier_request_id=request_uuid, error=repr(err))
                continue
            if state.status == "live":
                continue
        async with tenant_tx(deps.db, tenant_id) as conn:
            if state is None:
                won = await fail_call(
                    conn,
                    call_id=call_id,
                    tenant_id=tenant_id,
                    from_statuses=OUTBOUND_OPEN,
                    event="placement_unresolved",
                    error=None,
                    now=deps.clock(),
                )
            elif state.status == "unknown":
                won = await fail_call(
                    conn,
                    call_id=call_id,
                    tenant_id=tenant_id,
                    from_statuses=OUTBOUND_OPEN,
                    event="placement_failed",
                    error="unknown to the carrier",
                    now=deps.clock(),
                )
            else:
                ended_at = state.ended_at or deps.clock()
                won = await mark_not_connected(conn, call_id=call_id, ended_reason="other", ended_at=ended_at)
                if won:
                    await conn.execute(
                        update(Call)
                        .where(Call.id == call_id)
                        .values(
                            billable_seconds=state.billable_seconds,
                            carrier_cause_code=state.cause_code,
                            carrier_ended_at=state.ended_at,
                        )
                    )
        resolved += won
    return resolved


async def guarded[T](branch: str, tenant_id: UUID, work: Awaitable[T], default: T) -> T:
    try:
        return await work
    except Exception:
        logger.exception("reconciler_branch_failed", branch=branch, tenant_id=str(tenant_id))
        return default


async def reconcile(deps: JobDeps) -> ReconcileReport:
    async with deps.db.connect() as conn:
        statuses = {"statuses": list(RECONCILER_STATUSES)}
        tenant_ids = (await conn.scalars(text("SELECT * FROM platform.list_tenants(:statuses)"), statuses)).all()
    adapter, report = PlivoAdapter(deps.http), ReconcileReport()
    for tenant_id in tenant_ids:
        report.lost += await guarded("end_lost_calls", tenant_id, end_lost_calls(deps, tenant_id), 0)
        slots = release_open_slots(deps, tenant_id)
        leaked, unclaimed = await guarded("release_open_slots", tenant_id, slots, (0, 0))
        report.leaked += leaked
        report.unclaimed += unclaimed
        report.redeferred += await guarded("redefer_postcall", tenant_id, redefer_postcall(deps, tenant_id), 0)
        report.cdr_filled += await guarded("fill_from_cdrs", tenant_id, fill_from_cdrs(deps, adapter, tenant_id), 0)
        report.dials_redeferred += await guarded("redefer_dials", tenant_id, redefer_dials(deps, tenant_id), 0)
        dialing = resolve_dialing(deps, adapter, tenant_id)
        report.dialing_resolved += await guarded("resolve_dialing", tenant_id, dialing, 0)
    return report


@app.periodic(cron="* * * * *")
@app.task(name="reconciler", queue="reconciler", pass_context=True)
async def reconciler(context: procrastinate.JobContext, timestamp: int) -> None:
    report = await reconcile(context.additional_context["deps"])
    logger.info("reconciled", timestamp=timestamp, **asdict(report))
