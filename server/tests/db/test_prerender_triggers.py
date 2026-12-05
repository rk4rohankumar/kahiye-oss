import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import procrastinate
import pytest
from factories import ensure_bucket, minio_fields
from sqlalchemy import select

from kahiye.audio import FakeSpeech, prerender_tenant
from kahiye.callsetup import prepare_call
from kahiye.compiler import CACHED_KEYS, PRERENDER_KINDS, load_platform_texts
from kahiye.contracts import CalleeContext, CallRequest, CallSetupInputs, TurnProfileRef, Voice
from kahiye.contracts.routing import RuleSetPut
from kahiye.core.audit import SYSTEM
from kahiye.core.db import tenant_tx
from kahiye.core.models.config import AudioCacheEntry
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage
from kahiye.jobs import app as jobs_app
from kahiye.tenants import configs
from kahiye.tenants.routing_rules import replace_rules
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import starter_agent, starter_persona

KEY = base64.b64encode(bytes(range(32))).decode()
PLATFORM = load_platform_texts()
NOW = datetime(2026, 10, 12, 6, 0, tzinfo=UTC)
WINDOW = {"days": ["mon", "tue", "wed", "thu", "fri"], "start": "09:00", "end": "18:00"}
FOUND = {"field": "callee.found", "op": "eq", "value": True}
DESK = {"label": "Front desk", "e164": "+919000000005", "hours": "24x7"}


@pytest.fixture
def storage(pg, minio) -> Storage:
    fields = {"env": "test", "provider_mode": "fake", "database_url": pg.app_rw_dsn, "dev_kms_key": KEY}
    return ensure_bucket(Settings.model_validate(fields | minio_fields(minio)), "audio_cache")


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


@pytest.fixture
async def tenant(rw_engine) -> TenantIds:
    return await create_tenant(
        rw_engine,
        slug="demo",
        legal_name="Demo",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=True,
        tenant_settings=TenantSettings(),
    )


def bilingual(**fields: Any) -> dict[str, Any]:
    hindi, english = starter_persona("hi-IN"), starter_persona("en-IN")
    persona = hindi.model_copy(
        update={
            "display_name": "Asha",
            "languages": ["hi-IN", "en-IN"],
            "greeting_style": hindi.greeting_style | english.greeting_style,
            "voice_by_language": hindi.voice_by_language | {"en-IN": Voice(speaker="anushka", pace=1.0)},
        }
    )
    return persona.model_dump(mode="json") | fields


def agent_json(persona_id: UUID, **fields: Any) -> dict[str, Any]:
    agent = starter_agent(persona_id=persona_id, locale="hi-IN", turn_profile=TurnProfileRef(name="pstn_c", version=1))
    english = starter_agent(
        persona_id=persona_id, locale="en-IN", turn_profile=TurnProfileRef(name="pstn_c", version=1)
    )
    return (
        agent.model_dump(mode="json")
        | {
            "directions": ["inbound"],
            "languages": {"default": "hi-IN", "allowed": ["hi-IN", "en-IN"], "code_switch": "hinglish"},
            "disclosure_purpose": agent.disclosure_purpose | english.disclosure_purpose,
        }
        | fields
    )


async def publish(rw_engine, jobs, tenant: TenantIds, kind: configs.Kind, slug: str, config: dict[str, Any]) -> UUID:
    row = await configs.create(
        rw_engine, tenant.tenant_id, kind, slug=slug, name=slug.title(), config=config, actor=SYSTEM
    )
    await configs.publish(rw_engine, jobs, tenant.tenant_id, kind, row.id, if_match=1, platform=PLATFORM, actor=SYSTEM)
    return row.id


async def entries(rw_engine, tenant: TenantIds) -> list[tuple[UUID, str, str, str]]:
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        rows = await conn.execute(
            select(
                AudioCacheEntry.persona_version_id,
                AudioCacheEntry.locale,
                AudioCacheEntry.kind,
                AudioCacheEntry.object_key,
            ).where(AudioCacheEntry.status == "ready")
        )
        return sorted((row[0], row[1], row[2], row[3]) for row in rows)


async def persona_version(rw_engine, tenant: TenantIds, persona_id: UUID) -> UUID:
    found = (await configs.get(rw_engine, tenant.tenant_id, "persona", persona_id)).current_version_id
    assert found is not None
    return found


async def test_prerender_covers_every_published_agent_and_allowed_locale(rw_engine, jobs, storage, tenant):
    persona_id = await publish(rw_engine, jobs, tenant, "persona", "asha", bilingual())
    await publish(rw_engine, jobs, tenant, "agent", "billing", agent_json(persona_id))
    await configs.create(
        rw_engine, tenant.tenant_id, "agent", slug="draft", name="Draft", config=agent_json(persona_id), actor=SYSTEM
    )
    report = await prerender_tenant(rw_engine, storage, FakeSpeech(), tenant.tenant_id)
    version = await persona_version(rw_engine, tenant, persona_id)
    found = {(pv, locale, kind) for pv, locale, kind, _ in await entries(rw_engine, tenant)}
    kinds = set(PRERENDER_KINDS.values())
    assert found == {(tenant.persona_version_id, "hi-IN", kind) for kind in kinds} | {
        (version, locale, kind) for locale in ("hi-IN", "en-IN") for kind in kinds
    }
    assert (report.rendered, report.skipped) == (27, 0)
    again = await prerender_tenant(rw_engine, storage, FakeSpeech(), tenant.tenant_id)
    assert (again.rendered, again.skipped) == (0, 27)


async def test_prerender_can_be_limited_to_one_agent(rw_engine, jobs, storage, tenant):
    persona_id = await publish(rw_engine, jobs, tenant, "persona", "asha", bilingual())
    agent_id = await publish(rw_engine, jobs, tenant, "agent", "billing", agent_json(persona_id))
    report = await prerender_tenant(rw_engine, storage, FakeSpeech(), tenant.tenant_id, agent_id=agent_id)
    version = await persona_version(rw_engine, tenant, persona_id)
    assert {pv for pv, *_ in await entries(rw_engine, tenant)} == {version}
    assert report.rendered == 18


async def test_windowed_hours_prerender_both_disclosures(rw_engine, jobs, storage, tenant):
    persona_id = await publish(rw_engine, jobs, tenant, "persona", "asha", bilingual())
    windowed = agent_json(
        persona_id,
        transfer={"targets": [DESK | {"hours": WINDOW}]},
        tools={"builtins": {"transfer_to_human": True}},
    )
    agent_id = await publish(rw_engine, jobs, tenant, "agent", "desk", windowed)
    await prerender_tenant(rw_engine, storage, FakeSpeech(), tenant.tenant_id, agent_id=agent_id)
    disclosures = [row for row in await entries(rw_engine, tenant) if row[2] == "disclosure"]
    assert sorted(row[1] for row in disclosures) == ["en-IN", "en-IN", "hi-IN", "hi-IN"]
    always = agent_json(persona_id, transfer={"targets": [DESK]}, tools={"builtins": {"transfer_to_human": True}})
    always_id = await publish(rw_engine, jobs, tenant, "agent", "always", always)
    report = await prerender_tenant(rw_engine, storage, FakeSpeech(), tenant.tenant_id, agent_id=always_id)
    assert (report.rendered, report.skipped) == (0, 18)


async def test_time_and_callee_texts_are_never_prerendered(rw_engine, jobs, storage, tenant):
    greeting = {"hi-IN": "Namaste {{ callee.first_name }}, kaise madad karoon?", "en-IN": "Hello, how can I help?"}
    persona_id = await publish(rw_engine, jobs, tenant, "persona", "asha", bilingual(greeting_style=greeting))
    disclosure = (
        "Today is {{ system.date }}. {{ tenant.brand }} {{ system.automated_notice }} {{ agent.purpose_statement }}"
        " {{ system.recording_notice }} {{ system.human_offer }}"
    )
    config = agent_json(persona_id, disclosure_template={"en-IN": disclosure})
    agent_id = await publish(rw_engine, jobs, tenant, "agent", "clock", config)
    await prerender_tenant(rw_engine, storage, FakeSpeech(), tenant.tenant_id, agent_id=agent_id)
    found = {(locale, kind) for _, locale, kind, _ in await entries(rw_engine, tenant)}
    assert ("hi-IN", "greeting") not in found and ("en-IN", "disclosure") not in found
    assert {("hi-IN", "disclosure"), ("en-IN", "greeting"), ("hi-IN", "escalation_alerted")} <= found
    assert len(found) == 16


@pytest.mark.parametrize("language", ["hi-IN", "en-IN"])
async def test_prerender_keys_match_what_compile_looks_up(rw_engine, jobs, storage, tenant, language):
    persona_id = await publish(rw_engine, jobs, tenant, "persona", "asha", bilingual())
    config = agent_json(persona_id, transfer={"targets": [DESK]}, tools={"builtins": {"transfer_to_human": True}})
    await publish(rw_engine, jobs, tenant, "agent", "desk", config)
    await prerender_tenant(rw_engine, storage, FakeSpeech(), tenant.tenant_id)
    keys = {object_key for *_, object_key in await entries(rw_engine, tenant)}
    inputs = CallSetupInputs(
        tenant_id=tenant.tenant_id,
        direction="web",
        call_id=UUID("0199a6f0-0000-7000-8000-000000000020"),
        request=CallRequest(source="api", agent="desk"),
        callee_fixture=CalleeContext(language=language),
        now=NOW,
        lookup_budget_ms=1500,
        retries=0,
    )
    compiled = (await prepare_call(rw_engine, inputs, env="test", dry_run=True)).compiled
    assert compiled.language.pinned == language
    texts = compiled.fixed_texts[language]
    assert PLATFORM.locales[language].human_offer in texts["disclosure"].text
    assert {key: texts[key].audio_key in keys for key in CACHED_KEYS} == dict.fromkeys(CACHED_KEYS, True)


async def test_recording_stopped_and_escalation_lines_are_prerendered(rw_engine, storage, tenant):
    await prerender_tenant(rw_engine, storage, FakeSpeech(), tenant.tenant_id)
    found = {kind for _, _, kind, _ in await entries(rw_engine, tenant)}
    assert {"recording_stopped", "escalation_handoff", "escalation_alerted"} <= found
    assert set(PRERENDER_KINDS) == CACHED_KEYS


async def test_prerender_plan_covers_rule_pairs(rw_engine, jobs, storage, tenant):
    meera = await publish(rw_engine, jobs, tenant, "persona", "meera", bilingual(display_name="Meera"))
    unused = await publish(rw_engine, jobs, tenant, "persona", "ravi", bilingual(display_name="Ravi"))
    rule = RuleSetPut.model_validate(
        {
            "rules": [
                {"name": "vip", "conditions": FOUND, "agent_id": str(tenant.agent_id), "persona_id": str(meera)},
                {"name": "plain", "conditions": FOUND, "agent_id": str(tenant.agent_id)},
            ],
            "default_agent_id": str(tenant.agent_id),
        }
    )
    await replace_rules(rw_engine, jobs, tenant.tenant_id, SYSTEM, rule, if_match=0)
    report = await prerender_tenant(rw_engine, storage, FakeSpeech(), tenant.tenant_id)
    found = {(pv, locale) for pv, locale, *_ in await entries(rw_engine, tenant)}
    meera_version = await persona_version(rw_engine, tenant, meera)
    assert found == {(tenant.persona_version_id, "hi-IN"), (meera_version, "hi-IN")}
    assert await persona_version(rw_engine, tenant, unused) not in {pv for pv, _ in found}
    limited = await prerender_tenant(rw_engine, storage, FakeSpeech(), tenant.tenant_id, agent_id=tenant.agent_id)
    assert (limited.rendered, limited.skipped) == (0, report.rendered)
