from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import procrastinate
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.contracts import E164, Locale
from kahiye.core.audit import Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.models.telephony import PhoneNumber
from kahiye.core.models.tenancy import Tenant
from kahiye.core.platform_settings import load_platform_settings
from kahiye.core.settings import Settings
from kahiye.jobs.audio import defer_fallback_publish, defer_prerender
from kahiye.tenants.settings import FloorAttestation, RecordingDays, TenantSettings

IST = ZoneInfo("Asia/Kolkata")
RETENTION_FIELDS = ("recordings_days", "transcripts_days")
PUBLISH_TRIGGERS = ("fallback_e164", "fallback_locale", "brand")


class AttestationInput(BaseModel):
    """Counsel's note; the server records who attested and when, so `by` and `at` are accepted but ignored."""

    model_config = ConfigDict(extra="forbid")

    note: str = Field(min_length=1, max_length=500)
    by: str | None = None
    at: AwareDatetime | None = None


class RetentionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recordings_days: RecordingDays = 90
    transcripts_days: int = Field(default=365, gt=0)
    floor_attestation: AttestationInput | None = None


class TenantSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retention: RetentionPatch | None = None
    recording_default: Literal["on", "off"] | None = None
    fallback_e164: E164 | None = None
    fallback_locale: Locale | None = None
    brand: dict[Locale, str] | None = None
    default_inbound_reserve_slots: int | None = Field(default=None, ge=0, le=20)


class RetentionBelowFloor(Exception):
    def __init__(self, fields: list[str], floor_days: int) -> None:
        super().__init__(f"{', '.join(fields)} below the {floor_days}-day retention floor")
        self.fields = fields
        self.floor_days = floor_days


class FallbackInUse(Exception):
    pass


def floor_applies(floor_from: date, now_date: date) -> bool:
    return now_date >= floor_from


def attested(prior: FloorAttestation | None, sent: AttestationInput, actor: Actor, now: datetime) -> FloorAttestation:
    """Keep the stored attestation when its note is resent unchanged; otherwise stamp the caller and the time."""
    if prior is not None and prior.note == sent.note:
        return prior
    return FloorAttestation(by=str(actor.id), at=now, note=sent.note)


def merged(current: TenantSettings, patch: TenantSettingsPatch, actor: Actor, now: datetime) -> TenantSettings:
    data: dict[str, Any] = current.model_dump()
    sent = patch.model_fields_set
    for key in ("fallback_e164", "fallback_locale"):
        if key in sent:
            data[key] = getattr(patch, key)
    for key in ("recording_default", "brand"):
        if (value := getattr(patch, key)) is not None:
            data[key] = value
    if (retention := patch.retention) is not None:
        data["retention"] |= {k: getattr(retention, k) for k in retention.model_fields_set - {"floor_attestation"}}
        if "floor_attestation" in retention.model_fields_set:
            sent = retention.floor_attestation
            prior = current.retention.floor_attestation
            data["retention"]["floor_attestation"] = sent and attested(prior, sent, actor, now).model_dump()
    if patch.default_inbound_reserve_slots is not None:
        data["limits"]["inbound_reserve_slots"] = patch.default_inbound_reserve_slots
    return TenantSettings.model_validate(data)


async def update_settings(
    db: AsyncEngine,
    jobs: procrastinate.App,
    settings: Settings,
    tenant_id: UUID,
    patch: TenantSettingsPatch,
    actor: Actor,
    now: datetime,
) -> TenantSettings:
    today = now.astimezone(IST).date()
    async with tenant_tx(db, tenant_id) as conn:
        row = await conn.scalar(select(Tenant.settings).with_for_update())
        before = TenantSettings.model_validate(row)
        after = merged(before, patch, actor, now)
        platform = await load_platform_settings(conn)
        if patch.retention is not None and floor_applies(platform.retention_floor_from, today):
            if after.retention.floor_attestation is None:
                cleared = before.retention.floor_attestation is not None
                below = [
                    name
                    for name in RETENTION_FIELDS
                    if (cleared or name in patch.retention.model_fields_set)
                    and getattr(after.retention, name) < platform.retention_floor_days
                ]
                if below:
                    raise RetentionBelowFloor(below, platform.retention_floor_days)
        if after.fallback_e164 is None and before.fallback_e164 is not None:
            inbound = await conn.scalar(
                select(func.count())
                .select_from(PhoneNumber)
                .where(PhoneNumber.inbound_enabled, PhoneNumber.released_at.is_(None))
            )
            if inbound:
                raise FallbackInUse("a number still takes inbound calls through the fallback")
        old, new = before.model_dump(mode="json"), after.model_dump(mode="json")
        changed = [key for key in new if new[key] != old[key]]
        if not changed:
            return after
        await conn.execute(update(Tenant).values(settings=new, updated_at=func.now()))
        await write_audit(
            conn,
            tenant_id,
            actor,
            "tenant.settings_changed",
            "tenant",
            str(tenant_id),
            before={key: old[key] for key in changed},
            after={key: new[key] for key in changed},
        )
    if any(key in changed for key in PUBLISH_TRIGGERS):
        await defer_prerender(jobs, tenant_id)
        await defer_fallback_publish(jobs, tenant_id)
    return after
