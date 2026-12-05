import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from uuid import UUID

import httpx
import structlog
from sqlalchemy import select, text

from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call
from kahiye.core.platform_settings import load_platform_settings
from kahiye.engine.deps import EngineDeps, ReplicaState
from kahiye.engine.webhooks import call_creds
from kahiye.postcall import LIVE_STATUSES, finish_call, release_slot
from kahiye.telephony.base import CarrierCreds
from kahiye.telephony.creds import CarrierCredsError
from kahiye.telephony.plivo.applications import PlivoApiError

IMAGE_SHA = "dev"
HEARTBEAT_S = 5.0
ELIGIBLE_S = 15.0
CARRIER_ERRORS = (httpx.HTTPError, PlivoApiError)
logger = structlog.get_logger()


def is_ready(replica: ReplicaState, now: float) -> bool:
    return replica.state == "ready" and replica.last_ok is not None and now - replica.last_ok < ELIGIBLE_S


async def heartbeat(deps: EngineDeps) -> bool:
    settings = deps.settings
    try:
        async with deps.db.begin() as conn:
            cap = settings.engine_cap or (await load_platform_settings(conn)).engine_default_cap
            await conn.execute(
                text("select platform.engine_heartbeat(:replica, :host, :az, :state, :cap, :image_sha, :env)"),
                {
                    "replica": settings.replica_id,
                    "host": settings.engine_host,
                    "az": settings.engine_az,
                    "state": deps.replica.state,
                    "cap": cap,
                    "image_sha": IMAGE_SHA,
                    "env": settings.env,
                },
            )
    except Exception as err:
        logger.error("replica_heartbeat_failed", state=deps.replica.state, error=repr(err))
        return False
    deps.replica.last_ok = time.monotonic()
    return True


async def hang_up_if_live(deps: EngineDeps, creds: CarrierCreds, carrier_call_id: str) -> None:
    try:
        state = await deps.adapter.lookup_call(creds, carrier_call_id)
    except CARRIER_ERRORS as err:
        logger.warning("replica_restart_lookup_failed", carrier_call_id=carrier_call_id, error=repr(err))
    else:
        if state.status != "live":
            return
    try:
        await deps.adapter.hangup(creds, carrier_call_id)
    except CARRIER_ERRORS as err:
        logger.error("replica_restart_hangup_failed", carrier_call_id=carrier_call_id, error=repr(err))


async def release_previous_slot(deps: EngineDeps, call_id: UUID, tenant_id: UUID) -> None:
    async with tenant_tx(deps.db, tenant_id) as conn:
        call = (await conn.execute(select(Call.status, Call.carrier_call_id).where(Call.id == call_id))).one_or_none()
        status, carrier_call_id = (call.status, call.carrier_call_id) if call else (None, None)
        logger.info("replica_restart_release", call_id=str(call_id), status=status)
        if status not in LIVE_STATUSES:
            await release_slot(conn, call_id, "replica_restart")
            return
        try:
            creds = await call_creds(deps, conn, call_id)
        except CarrierCredsError as err:
            logger.error("replica_restart_creds_failed", call_id=str(call_id), error=str(err))
            creds = None
    if creds is not None and carrier_call_id:
        await hang_up_if_live(deps, creds, carrier_call_id)
    await finish_call(
        deps.db,
        deps.jobs,
        tenant_id=tenant_id,
        call_id=call_id,
        ended_reason="engine_crash",
        slot_reason="replica_restart",
        source="replica_startup",
    )


async def release_previous_slots(deps: EngineDeps) -> int:
    async with deps.db.begin() as conn:
        slots = (
            await conn.execute(
                text("select call_id, tenant_id from platform.open_engine_slots(:replica)"),
                {"replica": deps.settings.replica_id},
            )
        ).all()
    for slot in slots:
        await release_previous_slot(deps, slot.call_id, slot.tenant_id)
    return len(slots)


async def run_replica(deps: EngineDeps) -> None:
    while True:
        try:
            if await heartbeat(deps):
                released = await release_previous_slots(deps)
                break
        except Exception as err:
            logger.error("replica_release_failed", error=repr(err))
        await asyncio.sleep(HEARTBEAT_S)
    deps.replica.state = "ready"
    logger.info("replica_ready", replica=deps.settings.replica_id, released=released)
    while True:
        await heartbeat(deps)
        await asyncio.sleep(HEARTBEAT_S)


@asynccontextmanager
async def replica_running(deps: EngineDeps) -> AsyncIterator[None]:
    task = asyncio.create_task(run_replica(deps))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        deps.replica.state = "stopped"
        await heartbeat(deps)
