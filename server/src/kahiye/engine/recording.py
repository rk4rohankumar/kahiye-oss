import asyncio
import io
import wave
from array import array
from datetime import date
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import Call, CallEvent
from kahiye.core.models.tenancy import Tenant
from kahiye.core.platform_settings import load_platform_settings
from kahiye.core.storage import RETENTION_TAGS, StorageError, recording_key
from kahiye.engine.deps import EngineDeps
from kahiye.tenants.settings import TenantSettings

RATE = 8000
logger = structlog.get_logger()


def retention_tag(recordings_days: int, *, attested: bool, floor_from: date, floor_days: int, today: date) -> str:
    if attested or today < floor_from or recordings_days >= floor_days:
        return f"{recordings_days}d"
    return next(tag for tag in RETENTION_TAGS if int(tag.removesuffix("d")) >= floor_days)


def trim_to_first_bot_sample(stereo: bytes) -> bytes:
    samples = array("h", stereo)
    first = next((index for index in range(1, len(samples), 2) if samples[index]), None)
    return b"" if first is None else stereo[(first - 1) * 2 :]


def stereo_wav(stereo: bytes, rate: int = RATE) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setnchannels(2)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(stereo)
    return out.getvalue()


async def append_event(
    conn: AsyncConnection, tenant_id: UUID, call_id: UUID, type: str, payload: dict[str, Any]
) -> None:
    last = await conn.scalar(select(func.coalesce(func.max(CallEvent.seq), 0)).where(CallEvent.call_id == call_id))
    await conn.execute(
        insert(CallEvent).values(
            id=new_id(), tenant_id=tenant_id, call_id=call_id, seq=(last or 0) + 1, type=type, payload=payload
        )
    )


async def upload_recording(deps: EngineDeps, *, tenant_id: UUID, call_id: UUID, day: date, stereo: bytes) -> None:
    async with tenant_tx(deps.db, tenant_id) as conn:
        retention = TenantSettings.model_validate(await conn.scalar(select(Tenant.settings))).retention
        platform = await load_platform_settings(conn)
    requested = f"{retention.recordings_days}d"
    tag = retention_tag(
        retention.recordings_days,
        attested=retention.floor_attestation is not None,
        floor_from=platform.retention_floor_from,
        floor_days=platform.retention_floor_days,
        today=deps.clock().date(),
    )
    key = recording_key(tenant_id, call_id, day)
    body = stereo_wav(trim_to_first_bot_sample(stereo))
    try:
        await asyncio.to_thread(deps.storage.put, "recordings", key, body, content_type="audio/wav", retention=tag)
    except StorageError as err:
        logger.error("recording_upload_failed", call_id=str(call_id), error=str(err))
        async with tenant_tx(deps.db, tenant_id) as conn:
            await conn.execute(update(Call).where(Call.id == call_id).values(recording_status="failed"))
            await append_event(conn, tenant_id, call_id, "error", {"kind": "recording_upload", "message": str(err)})
        return
    async with tenant_tx(deps.db, tenant_id) as conn:
        await conn.execute(
            update(Call).where(Call.id == call_id).values(recording_status="uploaded", recording_key=key)
        )
        if tag != requested:
            await append_event(
                conn, tenant_id, call_id, "recording_retention_raised", {"requested": requested, "applied": tag}
            )
    logger.info("recording_uploaded", call_id=str(call_id), bytes=len(body), retention=tag)
