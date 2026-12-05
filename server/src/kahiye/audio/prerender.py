import asyncio
from collections import Counter
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.audio.speech import Speech, SpeechError
from kahiye.callsetup import DefaultAgent, load_default_agent
from kahiye.compiler import (
    CALLEE_ROOTS,
    PRERENDER_KINDS,
    PlatformTexts,
    TextInputs,
    effective_recording,
    fixed_text_cache_key,
    fixed_text_templates,
    load_platform_texts,
    render_fixed_texts,
    template_paths,
)
from kahiye.contracts import AgentConfig, Locale, PersonaConfig
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import Agent, AgentVersion, AudioCacheEntry, Persona, PersonaVersion, RoutingRuleRow
from kahiye.core.storage import Storage, StorageError, audio_cache_key

LIVE_PATHS = frozenset({"system.now", "system.date", "system.weekday", "system.call_direction"})
LIVE_ROOTS = CALLEE_ROOTS | {"callee"}


@dataclass(frozen=True)
class AudioReadiness:
    persona_version_id: UUID
    persona_slug: str
    locale: Locale
    ready: int
    pending: int
    failed: int
    missing: int


@dataclass
class PrerenderReport:
    rendered: int
    skipped: int


class PrerenderError(Exception):
    pass


@dataclass(frozen=True)
class _Clip:
    persona_version_id: UUID
    cache_key: str
    kind: str
    locale: Locale
    text: str
    persona: PersonaConfig
    persona_slug: str
    status: str


def is_live(template: str) -> bool:
    return any(path in LIVE_PATHS or path.split(".")[0] in LIVE_ROOTS for path in template_paths(template))


def human_offer_states(agent: AgentConfig) -> tuple[bool, ...]:
    targets = agent.transfer.targets if agent.tools.builtins.transfer_to_human else []
    if not targets:
        return (False,)
    return (True,) if all(target.hours == "24x7" for target in targets) else (True, False)


async def _set_status(db: AsyncEngine, tenant_id: UUID, entry_id: UUID, status: str) -> None:
    async with tenant_tx(db, tenant_id) as conn:
        await conn.execute(
            update(AudioCacheEntry).where(AudioCacheEntry.id == entry_id).values(status=status, updated_at=func.now())
        )


async def _rule_personas(conn: AsyncConnection, agent_id: UUID | None) -> dict[UUID, set[UUID]]:
    query = select(RoutingRuleRow.agent_id, RoutingRuleRow.persona_id).where(RoutingRuleRow.persona_id.is_not(None))
    if agent_id is not None:
        query = query.where(RoutingRuleRow.agent_id == agent_id)
    found: dict[UUID, set[UUID]] = {}
    for rule_agent, persona_id in await conn.execute(query):
        if persona_id is not None:
            found.setdefault(rule_agent, set()).add(persona_id)
    return found


async def _plan_persona(
    conn: AsyncConnection,
    clips: dict[tuple[UUID, str], _Clip],
    platform: PlatformTexts,
    default: DefaultAgent,
    name: str,
    agent: AgentConfig,
    persona_id: UUID,
) -> None:
    persona_row = (
        await conn.execute(
            select(PersonaVersion.id, PersonaVersion.config, Persona.slug)
            .join(Persona, Persona.current_version_id == PersonaVersion.id)
            .where(Persona.id == persona_id)
        )
    ).one_or_none()
    if persona_row is None:
        return
    persona_version_id, persona = persona_row.id, PersonaConfig.model_validate(persona_row.config)
    entries = await conn.execute(
        select(AudioCacheEntry.cache_key, AudioCacheEntry.status).where(
            AudioCacheEntry.persona_version_id == persona_version_id, AudioCacheEntry.format == "ulaw8k"
        )
    )
    statuses = dict(entries.all())
    for offer in human_offer_states(agent):
        inputs = TextInputs(
            agent=agent,
            agent_name=name,
            persona=persona,
            brand=default.settings.brand,
            legal_name=default.legal_name,
            constants=default.settings.constants,
            recording=effective_recording(agent, default.settings.recording_default),
            human_offer=offer,
        )
        for locale in (locale for locale in agent.languages.allowed if locale in persona.voice_by_language):
            voice = persona.voice_by_language[locale]
            templates = fixed_text_templates(inputs, platform, locale)
            texts = render_fixed_texts(inputs, platform, locale)
            for key, kind in PRERENDER_KINDS.items():
                if is_live(templates[key]):
                    continue
                cache_key = fixed_text_cache_key(texts[key], locale, voice)
                if (persona_version_id, cache_key) in clips:
                    continue
                status = statuses.get(cache_key, "missing")
                clips[(persona_version_id, cache_key)] = _Clip(
                    persona_version_id, cache_key, kind, locale, texts[key], persona, persona_row.slug, status
                )


async def _plan(db: AsyncEngine, tenant_id: UUID, agent_id: UUID | None) -> list[_Clip]:
    """Every published agent's default persona plus every rule's agent-persona pair (Ruling 23)."""
    platform, clips = load_platform_texts(), {}
    async with tenant_tx(db, tenant_id) as conn:
        default = await load_default_agent(conn, tenant_id)
        query = (
            select(Agent.id, Agent.name, AgentVersion.config)
            .join(AgentVersion, AgentVersion.id == Agent.current_version_id)
            .where(Agent.archived_at.is_(None))
            .order_by(Agent.slug)
        )
        agents = (await conn.execute(query if agent_id is None else query.where(Agent.id == agent_id))).all()
        rule_personas = await _rule_personas(conn, agent_id)
        for found_id, name, config in agents:
            agent = AgentConfig.model_validate(config)
            extra = sorted(rule_personas.get(found_id, set()) - {agent.default_persona_id})
            for persona_id in (agent.default_persona_id, *extra):
                await _plan_persona(conn, clips, platform, default, name, agent, persona_id)
    return list(clips.values())


async def _clips(db: AsyncEngine, tenant_id: UUID, agent_id: UUID | None) -> tuple[list[_Clip], int]:
    plan = await _plan(db, tenant_id, agent_id)
    return [clip for clip in plan if clip.status != "ready"], sum(clip.status == "ready" for clip in plan)


async def audio_readiness(db: AsyncEngine, tenant_id: UUID, agent_id: UUID | None) -> list[AudioReadiness]:
    groups: dict[tuple[UUID, str, Locale], Counter[str]] = {}
    for clip in await _plan(db, tenant_id, agent_id):
        groups.setdefault((clip.persona_version_id, clip.persona_slug, clip.locale), Counter())[clip.status] += 1
    return [
        AudioReadiness(version_id, slug, locale, c["ready"], c["pending"], c["failed"], c["missing"])
        for (version_id, slug, locale), c in sorted(groups.items(), key=lambda item: item[0][1:])
    ]


async def prerender_tenant(
    db: AsyncEngine, storage: Storage, speech: Speech, tenant_id: UUID, *, agent_id: UUID | None = None
) -> PrerenderReport:
    clips, skipped = await _clips(db, tenant_id, agent_id)
    report = PrerenderReport(rendered=0, skipped=skipped)
    for clip in clips:
        object_key = audio_cache_key(tenant_id, clip.persona_version_id, clip.cache_key)
        entry = insert(AudioCacheEntry).values(
            id=new_id(),
            tenant_id=tenant_id,
            cache_key=clip.cache_key,
            kind=clip.kind,
            locale=clip.locale,
            persona_version_id=clip.persona_version_id,
            format="ulaw8k",
            object_key=object_key,
            status="pending",
        )
        pending = entry.on_conflict_do_update(
            constraint="audio_cache_entries_entry_key",
            set_={"status": "pending", "object_key": object_key, "updated_at": func.now()},
        ).returning(AudioCacheEntry.id)
        async with tenant_tx(db, tenant_id) as conn:
            entry_id = (await conn.execute(pending)).scalar_one()
        try:
            audio = await speech.synthesise(clip.text, clip.locale, clip.persona.voice_by_language[clip.locale])
            await asyncio.to_thread(storage.put, "audio_cache", object_key, audio, content_type="audio/basic")
        except (SpeechError, StorageError) as err:
            await _set_status(db, tenant_id, entry_id, "failed")
            raise PrerenderError(f"{clip.kind} {clip.locale}: {err}") from err
        await _set_status(db, tenant_id, entry_id, "ready")
        report.rendered += 1
    return report
