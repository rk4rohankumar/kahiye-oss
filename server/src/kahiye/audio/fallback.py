import asyncio
import hashlib
import io
import wave
from dataclasses import dataclass
from uuid import UUID

import audioop
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.audio.speech import Speech
from kahiye.callsetup import load_default_agent
from kahiye.compiler import load_platform_texts
from kahiye.contracts import Locale, Voice
from kahiye.core.db import tenant_tx
from kahiye.core.models.telephony import PhoneNumber
from kahiye.core.models.tenancy import Tenant
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage, busy_wav_key, fallback_wav_key, fallback_xml_key
from kahiye.telephony.plivo.xml import busy_xml
from kahiye.tenants.settings import TenantSettings


class FallbackRefused(Exception):
    pass


@dataclass(frozen=True)
class FallbackPlan:
    locale: Locale
    voice: Voice
    dial_e164: str
    caller_id_e164: str
    play_url: str | None


def wav_8k(ulaw: bytes) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(8000)
        writer.writeframes(audioop.ulaw2lin(ulaw, 2))
    return buffer.getvalue()


def fallback_xml(*, play_url: str | None, dial_e164: str, caller_id_e164: str) -> str:
    return busy_xml(dial_e164, caller_id_e164, play_url)


def xml_hash(xml: str) -> str:
    return "sha256:" + hashlib.sha256(xml.encode()).hexdigest()


async def fallback_plan(conn: AsyncConnection, settings: Settings, tenant_id: UUID) -> FallbackPlan:
    tenant = TenantSettings.model_validate(await conn.scalar(select(Tenant.settings).where(Tenant.id == tenant_id)))
    if tenant.fallback_e164 is None or tenant.fallback_locale is None:
        raise FallbackRefused("set fallback_e164 and fallback_locale before publishing the fallback XML")
    caller_id = await conn.scalar(
        select(PhoneNumber.e164).where(PhoneNumber.released_at.is_(None)).order_by(PhoneNumber.created_at).limit(1)
    )
    if caller_id is None:
        raise FallbackRefused("the tenant has no live number to use as the fallback caller ID")
    persona = (await load_default_agent(conn, tenant_id)).persona
    if (voice := persona.voice_by_language.get(tenant.fallback_locale)) is None:
        raise FallbackRefused(f"the default persona has no voice for {tenant.fallback_locale}")
    base = settings.fallback_base_url
    play_url = None if base is None else f"{base.rstrip('/')}/{fallback_wav_key(tenant_id, tenant.fallback_locale)}"
    return FallbackPlan(tenant.fallback_locale, voice, tenant.fallback_e164, caller_id, play_url)


def plan_xml(plan: FallbackPlan) -> str:
    return fallback_xml(play_url=plan.play_url, dial_e164=plan.dial_e164, caller_id_e164=plan.caller_id_e164)


async def fallback_is_current(conn: AsyncConnection, settings: Settings, tenant_id: UUID) -> bool:
    try:
        plan = await fallback_plan(conn, settings, tenant_id)
    except FallbackRefused:
        return False
    stored = await conn.scalar(select(Tenant.fallback_xml_hash).where(Tenant.id == tenant_id))
    return stored == xml_hash(plan_xml(plan))


async def publish_fallback_xml(
    db: AsyncEngine, storage: Storage, speech: Speech, settings: Settings, tenant_id: UUID
) -> str:
    async with tenant_tx(db, tenant_id) as conn:
        plan = await fallback_plan(conn, settings, tenant_id)
    texts = load_platform_texts().locales[plan.locale]
    busy = wav_8k(await speech.synthesise(texts.busy_line, plan.locale, plan.voice))
    apology = wav_8k(await speech.synthesise(texts.fallback_apology, plan.locale, plan.voice))
    xml = plan_xml(plan)
    for key, body, content_type in (
        (busy_wav_key(tenant_id, plan.locale), busy, "audio/wav"),
        (fallback_wav_key(tenant_id, plan.locale), apology, "audio/wav"),
        (fallback_xml_key(tenant_id), xml.encode(), "application/xml"),
    ):
        await asyncio.to_thread(storage.put, "fallback", key, body, content_type=content_type)
    digest = xml_hash(xml)
    async with tenant_tx(db, tenant_id) as conn:
        await conn.execute(update(Tenant).where(Tenant.id == tenant_id).values(fallback_xml_hash=digest))
    return digest
