import secrets
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import httpx
import structlog
from sqlalchemy import Row, case, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.contracts import CallEscalatedData, WebhookContact, WebhookEvent
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import Kms
from kahiye.core.models.integrations import Integration, WebhookDelivery
from kahiye.core.models.runtime import Call, CallEvent, Contact
from kahiye.core.safe_http import SafeHttp, UnsafeUrl
from kahiye.core.secret_store import load_sealed, unseal
from kahiye.core.signing import SIGNATURE_HEADER, sign

RETRY_SCHEDULE_S = (60, 120, 300, 600, 1800, 3600, 7200, 14400, 21600, 28800)
MAX_IN_FLIGHT_PER_ENDPOINT = 2
STALE_DELIVERING_S = 60
ERROR_CHARS = 200
logger = structlog.get_logger()


def new_event_id() -> str:
    return "evt_" + secrets.token_hex(10)


def first_line(text: str) -> str:
    return (text.strip().splitlines() or [""])[0][:ERROR_CHARS]


async def create_event(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    event_type: Literal["call.escalated"],
    payload_ref: dict[str, Any],
    queue: Literal["webhooks", "urgent"],
    is_test: bool,
) -> list[UUID]:
    if is_test:
        return []
    integrations = await conn.scalars(
        select(Integration.id).where(
            Integration.kind == "webhook", Integration.enabled, Integration.events.contains([event_type])
        )
    )
    event_id, ids = new_event_id(), []
    for integration_id in integrations:
        ids.append(new_id())
        await conn.execute(
            insert(WebhookDelivery).values(
                id=ids[-1],
                tenant_id=tenant_id,
                event_id=event_id,
                integration_id=integration_id,
                event_type=event_type,
                payload_ref=payload_ref,
                queue=queue,
            )
        )
    return ids


async def build_envelope(conn: AsyncConnection, delivery: Row[Any]) -> bytes:
    ref = delivery.payload_ref
    call = (await conn.execute(select(Call.id, Call.contact_id).where(Call.id == UUID(ref["call_id"])))).one()
    event = (
        await conn.execute(
            select(CallEvent.payload, CallEvent.created_at).where(
                CallEvent.call_id == call.id, CallEvent.seq == ref["event_seq"]
            )
        )
    ).one()
    contact = None
    if call.contact_id is not None:
        external_id = await conn.scalar(select(Contact.external_id).where(Contact.id == call.contact_id))
        contact = WebhookContact(id=call.contact_id, external_id=external_id)
    payload = event.payload
    envelope = WebhookEvent(
        id=delivery.event_id,
        type=delivery.event_type,
        occurred_at=event.created_at,
        tenant_id=delivery.tenant_id,
        data=CallEscalatedData(
            call_id=call.id,
            contact=contact,
            source=payload["source"],
            reason=payload.get("reason"),
            phrase=payload.get("phrase"),
            target_label=payload["target"],
            transfer_status=payload["outcome"],
        ),
    )
    return envelope.model_dump_json().encode()


def _next(attempt: int, delivered: bool, now: datetime) -> tuple[str, datetime | None]:
    if delivered:
        return "delivered", None
    if attempt > len(RETRY_SCHEDULE_S):
        return "failed", None
    return "pending", now + timedelta(seconds=RETRY_SCHEDULE_S[attempt - 1])


async def deliver_once(
    db: AsyncEngine, kms: Kms, http: SafeHttp, *, tenant_id: UUID, delivery_id: UUID, now: datetime
) -> str:
    async with tenant_tx(db, tenant_id) as conn:
        delivery = (
            await conn.execute(
                update(WebhookDelivery)
                .where(WebhookDelivery.id == delivery_id, WebhookDelivery.status == "pending")
                .values(status="delivering", updated_at=func.now())
                .returning(WebhookDelivery)
            )
        ).one_or_none()
        if delivery is None:
            return (
                await conn.scalar(select(WebhookDelivery.status).where(WebhookDelivery.id == delivery_id)) or "missing"
            )
        integration = (
            await conn.execute(
                select(Integration.url, Integration.signing_secret_ids).where(Integration.id == delivery.integration_id)
            )
        ).one()
        sealed = await load_sealed(conn, integration.signing_secret_ids)
        body = await build_envelope(conn, delivery)
    signing = [unseal(kms, tenant_id, secret) for secret in sealed]
    headers = {
        "Content-Type": "application/json",
        SIGNATURE_HEADER: sign(signing, body, int(now.timestamp())),
        "X-Kahiye-Event-Id": delivery.event_id,
        "X-Kahiye-Request-Id": "req_" + secrets.token_hex(10),
    }
    status_code, error = None, None
    try:
        response = await http.post(integration.url, content=body, headers=headers)
        status_code = response.status_code
        if not 200 <= status_code < 300:
            error = first_line(f"HTTP {status_code}: {response.body.decode(errors='replace')}")
    except (UnsafeUrl, httpx.HTTPError, TimeoutError) as err:
        error = first_line(f"{type(err).__name__}: {err}")
    attempt = delivery.attempt + 1
    status, next_at = _next(attempt, error is None, now)
    values: dict[str, Any] = {"status": status, "attempt": attempt, "last_status_code": status_code}
    values |= {"last_error": error, "updated_at": func.now()} | ({"next_attempt_at": next_at} if next_at else {})
    async with tenant_tx(db, tenant_id) as conn:
        written = await conn.scalar(
            update(WebhookDelivery)
            .where(
                WebhookDelivery.id == delivery_id,
                WebhookDelivery.status == "delivering",
                WebhookDelivery.attempt == delivery.attempt,
            )
            .values(values)
            .returning(WebhookDelivery.id)
        )
        if written is None:
            # Reclaimed while this attempt was in flight: the reclaim's row stands.
            status = await conn.scalar(select(WebhookDelivery.status).where(WebhookDelivery.id == delivery_id))
            logger.warning("webhook_attempt_superseded", delivery_id=str(delivery_id), event_id=delivery.event_id)
            return status or "missing"
    logger.info(
        "webhook_attempt",
        delivery_id=str(delivery_id),
        event_id=delivery.event_id,
        event_type=delivery.event_type,
        attempt=attempt,
        status=status,
        status_code=status_code,
    )
    return status


async def reclaim_stale(db: AsyncEngine, now: datetime) -> int:
    async with db.begin() as conn:
        stale = (
            await conn.execute(
                text("select id, tenant_id from platform.stale_webhook_deliveries(:before)"),
                {"before": now - timedelta(seconds=STALE_DELIVERING_S)},
            )
        ).all()
    last = len(RETRY_SCHEDULE_S)
    for row in stale:
        async with tenant_tx(db, row.tenant_id) as conn:
            await conn.execute(
                update(WebhookDelivery)
                .where(
                    WebhookDelivery.id == row.id,
                    WebhookDelivery.status == "delivering",
                    WebhookDelivery.updated_at < now - timedelta(seconds=STALE_DELIVERING_S),
                )
                .values(
                    status=case((WebhookDelivery.attempt + 1 > last, "failed"), else_="pending"),
                    attempt=WebhookDelivery.attempt + 1,
                    next_attempt_at=now,
                    last_error="stale delivering",
                    updated_at=func.now(),
                )
            )
        logger.warning("webhook_reclaimed", delivery_id=str(row.id))
    return len(stale)
