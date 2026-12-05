import asyncio
import json
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
import respx
from callee_world import (
    PINNED_URL,
    add_rule,
    configure_lookup,
    contacts,
    declare,
    gate_on,
    lookup_client,
    premium_rule,
    set_number_default,
    upload,
)
from factories import insert_phone_number, insert_row
from psycopg import sql
from psycopg.types.json import Jsonb
from routing_parity import comparable
from sqlalchemy import func, insert, select, update
from structlog.testing import capture_logs

from kahiye.callee.contacts import lock_phone
from kahiye.callsetup import (
    PrepareRefused,
    PublishedPersona,
    find_published_agent,
    find_published_persona,
    prepare_call,
)
from kahiye.compiler import CompileInputs, compile_call, fixed_text_cache_key, load_platform_texts
from kahiye.contracts import (
    AgentConfig,
    CalleeContext,
    CallRequest,
    CallSetupInputs,
    ComplianceSnapshot,
    Faults,
    TurnProfile,
    TurnProfileRef,
    Voice,
    config_hash,
)
from kahiye.contracts.callsetup import Chosen, LookupTrace
from kahiye.core.audit import SYSTEM
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import Agent, AgentVersion, AudioCacheEntry, Persona, PersonaVersion
from kahiye.core.models.runtime import Contact
from kahiye.core.models.telephony import PhoneNumber
from kahiye.tenants import configs
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import starter_agent, starter_persona

CALL_ID = UUID("0199a6f0-0000-7000-8000-000000000020")
NOW = datetime(2026, 9, 28, 10, 0, tzinfo=UTC)
VOICE = Voice(speaker="shreya", pace=1.0)
PSTN_C = json.loads((files("kahiye") / "profiles" / "pstn_c.json").read_text())
PSTN_V1 = json.loads((files("kahiye") / "profiles" / "pstn_v1.json").read_text())


async def demo(engine, *, internal: bool = False) -> tuple[TenantIds, UUID]:
    ids = await create_tenant(
        engine,
        slug="demo",
        legal_name="Demo",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=internal,
        tenant_settings=TenantSettings(),
    )
    return ids, await insert_phone_number(engine, ids.tenant_id, e164="+919000000001")


def setup(ids: TenantIds, number_id: UUID, **fields: Any) -> CallSetupInputs:
    values = {
        "tenant_id": ids.tenant_id,
        "direction": "inbound",
        "phone_number_id": number_id,
        "from_e164": "+919000000002",
        "to_e164": "+919000000001",
        "carrier_call_id": "00000000-0000-4000-8000-000000000001",
        "call_id": CALL_ID,
        "now": NOW,
        "lookup_budget_ms": 1500,
        "retries": 0,
    }
    return CallSetupInputs.model_validate(values | fields)


async def set_test_turn_profile(engine, ids: TenantIds, number_id: UUID, profile: dict[str, Any]) -> None:
    async with tenant_tx(engine, ids.tenant_id) as conn:
        await conn.execute(update(PhoneNumber).where(PhoneNumber.id == number_id).values(test_turn_profile=profile))


async def set_test_faults(engine, ids: TenantIds, number_id: UUID, faults: dict[str, Any]) -> None:
    async with tenant_tx(engine, ids.tenant_id) as conn:
        await conn.execute(update(PhoneNumber).where(PhoneNumber.id == number_id).values(test_faults=faults))


async def add_audio(engine, ids: TenantIds, text: str, kind: str, status: str, fmt: str = "ulaw8k") -> str:
    object_key = f"{ids.tenant_id}/personas/{ids.persona_version_id}/{kind}-{fmt}.ulaw"
    async with tenant_tx(engine, ids.tenant_id) as conn:
        await conn.execute(
            insert(AudioCacheEntry).values(
                id=new_id(),
                tenant_id=ids.tenant_id,
                cache_key=fixed_text_cache_key(text, "hi-IN", VOICE),
                kind=kind,
                locale="hi-IN",
                persona_version_id=ids.persona_version_id,
                format=fmt,
                object_key=object_key,
                status=status,
            )
        )
    return object_key


def row_counts(pg) -> dict[str, int]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        tables = conn.execute("select tablename from pg_tables where schemaname = 'app' order by 1").fetchall()
        tables = [sql.Identifier("app", name) for (name,) in tables] + [sql.Identifier("procrastinate_jobs")]
        count = sql.SQL("select count(*) from {}")
        return {table.as_string(conn): conn.execute(count.format(table)).fetchall()[0][0] for table in tables}


async def test_prepare_inbound_compiles_the_tenant_default_agent(rw_engine):
    ids, number_id = await demo(rw_engine)
    inputs = setup(ids, number_id)
    prepared = await prepare_call(rw_engine, inputs, env="test", dry_run=False)
    expected = compile_call(
        CompileInputs(
            call_id=CALL_ID,
            tenant_id=ids.tenant_id,
            direction="inbound",
            is_test=False,
            agent_name="Starter agent",
            agent_version_id=ids.agent_version_id,
            agent=starter_agent(
                persona_id=ids.persona_id, locale="hi-IN", turn_profile=TurnProfileRef(name="pstn_v1", version=1)
            ),
            persona_version_id=ids.persona_version_id,
            persona=starter_persona("hi-IN"),
            brand={},
            legal_name="Demo",
            constants={},
            recording_default="on",
            platform=load_platform_texts(),
            turn_profile=TurnProfile.model_validate(PSTN_V1),
            turn_profile_override=None,
            faults_allowed=True,
            faults=None,
            sonnet5_live_thinking="disabled",
            ready_audio={},
            now=NOW,
            agent_draft_revision=None,
            callee=CalleeContext(),
            request_variables={},
            tenant_timezone="Asia/Kolkata",
            escalation_phrases={},
            visible_attributes=frozenset(),
            ruleset_version=0,
        )
    )
    assert prepared.compiled == expected
    assert prepared.config_hash == config_hash(expected)
    assert prepared.decision.inputs_digest.startswith("sha256:")
    assert prepared.decision.ruleset_version == 0
    assert prepared.decision.chosen == Chosen(
        source="tenant_default",
        rank=5,
        agent_version_id=ids.agent_version_id,
        persona_version_id=ids.persona_version_id,
        language="hi-IN",
    )
    assert (prepared.decision.warnings, prepared.decision.lookup, prepared.decision.rules) == (
        [],
        LookupTrace(outcome="not_configured"),
        [],
    )
    assert prepared.compliance == ComplianceSnapshot(
        purpose="service", recording=True, disclosure_template_version=expected.compliance.disclosure_template_version
    )
    assert prepared.callee == CalleeContext()


async def test_prepare_carries_audio_keys_for_ready_entries_only(rw_engine):
    ids, number_id = await demo(rw_engine)
    texts = (await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)).compiled.fixed_texts
    disclosure, greeting = texts["hi-IN"]["disclosure"].text, texts["hi-IN"]["greeting"].text
    await add_audio(rw_engine, ids, disclosure, "disclosure", "pending")
    await add_audio(rw_engine, ids, disclosure, "disclosure", "ready", fmt="wav8k")
    greeting_key = await add_audio(rw_engine, ids, greeting, "greeting", "ready")
    texts = (await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)).compiled.fixed_texts
    assert (texts["hi-IN"]["disclosure"].audio_key, texts["hi-IN"]["greeting"].audio_key) == (None, greeting_key)
    assert texts["hi-IN"]["farewell"].audio_key is None


async def test_prepare_honours_test_turn_profile_where_faults_are_allowed(rw_engine):
    ids, number_id = await demo(rw_engine)
    await set_test_turn_profile(
        rw_engine, ids, number_id, PSTN_C | {"silence": PSTN_C["silence"] | {"idle_timeout_s": 2}}
    )
    prepared = await prepare_call(rw_engine, setup(ids, number_id), env="dev", dry_run=False)
    profile = prepared.compiled.turn_profile
    assert (profile.name, profile.config.silence.idle_timeout_s, prepared.decision.warnings) == (
        "pstn_c+override",
        2,
        [],
    )
    assert profile.hash == config_hash(profile.config)


async def test_internal_tenants_allow_the_override_in_any_environment(rw_engine):
    ids, number_id = await demo(rw_engine, internal=True)
    await set_test_turn_profile(rw_engine, ids, number_id, PSTN_C)
    prepared = await prepare_call(rw_engine, setup(ids, number_id), env="prod", dry_run=False)
    assert prepared.compiled.turn_profile.name == "pstn_c+override"


async def test_prepare_drops_the_override_elsewhere_with_a_warning(rw_engine):
    ids, number_id = await demo(rw_engine)
    await set_test_turn_profile(
        rw_engine, ids, number_id, PSTN_C | {"silence": PSTN_C["silence"] | {"idle_timeout_s": 2}}
    )
    prepared = await prepare_call(rw_engine, setup(ids, number_id), env="staging", dry_run=False)
    assert (prepared.compiled.turn_profile.name, prepared.decision.warnings) == (
        "pstn_v1",
        ["turn_profile_refused"],
    )
    await set_test_turn_profile(rw_engine, ids, number_id, PSTN_C | {"vad": {}})
    prepared = await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)
    assert (prepared.compiled.turn_profile.name, prepared.decision.warnings) == (
        "pstn_v1",
        ["test_turn_profile_invalid"],
    )


async def test_inbound_number_faults_are_compiled_into_policies(rw_engine):
    ids, number_id = await demo(rw_engine)
    await set_test_faults(rw_engine, ids, number_id, {"stt_fail_after_s": 20})
    prepared = await prepare_call(rw_engine, setup(ids, number_id), env="dev", dry_run=False)
    assert (prepared.compiled.policies.faults, prepared.decision.warnings) == (Faults(stt_fail_after_s=20), [])


async def test_outbound_ignores_the_from_numbers_test_columns(rw_engine):
    ids, number_id = await demo(rw_engine)
    await set_test_faults(rw_engine, ids, number_id, {"stt_fail_after_s": 20})
    await set_test_turn_profile(rw_engine, ids, number_id, PSTN_C)
    prepared = await prepare_call(rw_engine, outbound(ids, number_id, None), env="dev", dry_run=False)
    assert (prepared.compiled.policies.faults, prepared.compiled.turn_profile.name, prepared.decision.warnings) == (
        None,
        "pstn_v1",
        [],
    )


async def test_outbound_request_override_and_faults_are_compiled(rw_engine):
    ids, number_id = await demo(rw_engine)
    override = TurnProfile.model_validate(PSTN_C | {"silence": PSTN_C["silence"] | {"idle_timeout_s": 2}})
    request = CallRequest(source="api", faults=Faults(llm_ttft_delay_s=5), turn_profile_override=override)
    prepared = await prepare_call(rw_engine, outbound(ids, number_id, request), env="test", dry_run=False)
    profile = prepared.compiled.turn_profile
    assert (profile.name, profile.config.silence.idle_timeout_s, profile.hash) == (
        "pstn_c+override",
        2,
        config_hash(profile.config),
    )
    assert (prepared.compiled.policies.faults, prepared.decision.warnings) == (Faults(llm_ttft_delay_s=5), [])


async def test_refused_number_faults_are_dropped_with_an_error_log_and_the_call_proceeds(rw_engine):
    ids, number_id = await demo(rw_engine)
    await set_test_faults(rw_engine, ids, number_id, {"stt_fail_after_s": 20})
    await set_test_turn_profile(rw_engine, ids, number_id, PSTN_C)
    with capture_logs() as logs:
        prepared = await prepare_call(rw_engine, setup(ids, number_id), env="staging", dry_run=False)
    assert (prepared.compiled.policies.faults, prepared.compiled.turn_profile.name) == (None, "pstn_v1")
    assert prepared.decision.warnings == ["faults_refused", "turn_profile_refused"]
    assert logs == [
        {
            "event": "call_override_dropped",
            "log_level": "error",
            "call_id": str(CALL_ID),
            "direction": "inbound",
            "warnings": ["faults_refused", "turn_profile_refused"],
        }
    ]


async def test_faults_refused_at_dial_are_dropped(rw_engine):
    ids, number_id = await demo(rw_engine)
    request = CallRequest(source="api", faults=Faults(llm_ttft_delay_s=5))
    with capture_logs() as logs:
        prepared = await prepare_call(rw_engine, outbound(ids, number_id, request), env="prod", dry_run=False)
    assert (prepared.compiled.policies.faults, prepared.decision.warnings) == (None, ["faults_refused"])
    assert [(log["event"], log["direction"]) for log in logs] == [("call_override_dropped", "outbound")]


async def test_invalid_number_faults_are_dropped_with_a_warning(rw_engine):
    ids, number_id = await demo(rw_engine)
    await set_test_faults(rw_engine, ids, number_id, {"lookup_hang": False})
    with capture_logs() as logs:
        prepared = await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)
    assert (prepared.compiled.policies.faults, prepared.decision.warnings, logs) == (
        None,
        ["test_faults_invalid"],
        [],
    )


async def test_prepare_accepts_an_anonymous_caller(rw_engine):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    inputs = setup(ids, number_id, from_e164=None)
    prepared = await prepare_call(rw_engine, inputs, env="test", dry_run=False)
    assert (prepared.compiled.call.contact_id, prepared.decision.chosen.source) == (None, "tenant_default")
    assert await contacts(rw_engine, ids.tenant_id) == []


async def test_prepare_writes_nothing(pg, rw_engine):
    ids, number_id = await demo(rw_engine)
    before = row_counts(pg)
    for dry_run in (False, True):
        await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=dry_run)
    assert row_counts(pg) == before


async def test_prepare_is_deterministic_for_fixed_inputs(rw_engine):
    ids, number_id = await demo(rw_engine)
    first = await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)
    second = await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)
    assert first == second


async def test_prepare_refuses_a_stale_agent_config(pg, rw_engine):
    ids, number_id = await demo(rw_engine)
    version_id = new_id()
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        insert_row(
            su,
            "agent_versions",
            id=version_id,
            tenant_id=ids.tenant_id,
            agent_id=ids.agent_id,
            version_no=2,
            config=Jsonb({"schema_version": 1}),
            config_hash="sha256:" + "0" * 64,
        )
        su.execute("update app.agents set current_version_id = %s where id = %s", (version_id, ids.agent_id))
    with pytest.raises(PrepareRefused, match="has no published default agent"):
        await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)


async def test_prepare_refuses_an_unpublished_default_agent(pg, rw_engine):
    ids, number_id = await demo(rw_engine)
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        su.execute("update app.agents set current_version_id = null where id = %s", (ids.agent_id,))
    with pytest.raises(PrepareRefused, match="has no published default agent"):
        await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)


def outbound(ids: TenantIds, number_id: UUID, request: CallRequest | None) -> CallSetupInputs:
    return setup(
        ids,
        number_id,
        direction="outbound",
        from_e164="+919000000001",
        to_e164="+919000000002",
        carrier_call_id=None,
        request=request,
        lookup_budget_ms=5000,
        retries=2,
    )


def agent_config(persona_id: UUID, **fields: Any) -> AgentConfig:
    starter = starter_agent(
        persona_id=persona_id, locale="hi-IN", turn_profile=TurnProfileRef(name="pstn_c", version=1)
    )
    return AgentConfig.model_validate(starter.model_dump() | fields)


async def publish_agent(engine, tenant_id: UUID, slug: str, config: AgentConfig, *, archived: bool = False) -> UUID:
    agent_id, version_id, data = new_id(), new_id(), config.model_dump(mode="json")
    async with tenant_tx(engine, tenant_id) as conn:
        await conn.execute(
            insert(Agent).values(
                id=agent_id,
                tenant_id=tenant_id,
                slug=slug,
                name=slug.title(),
                draft_config=data,
                current_version_id=version_id,
                archived_at=func.now() if archived else None,
            )
        )
        await conn.execute(
            insert(AgentVersion).values(
                id=version_id,
                tenant_id=tenant_id,
                agent_id=agent_id,
                version_no=1,
                config=data,
                config_hash=config_hash(config),
            )
        )
    return version_id


async def publish_persona(engine, tenant_id: UUID, slug: str, locale: str = "hi-IN") -> tuple[UUID, UUID]:
    persona_id, version_id = new_id(), new_id()
    config = starter_persona(locale).model_copy(update={"display_name": slug.title()})
    data = config.model_dump(mode="json")
    async with tenant_tx(engine, tenant_id) as conn:
        await conn.execute(
            insert(Persona).values(
                id=persona_id,
                tenant_id=tenant_id,
                slug=slug,
                name=slug.title(),
                draft_config=data,
                current_version_id=version_id,
            )
        )
        await conn.execute(
            insert(PersonaVersion).values(
                id=version_id,
                tenant_id=tenant_id,
                persona_id=persona_id,
                version_no=1,
                config=data,
                config_hash=config_hash(config),
            )
        )
    return persona_id, version_id


async def test_prepare_uses_the_requested_agent_and_persona(rw_engine):
    ids, number_id = await demo(rw_engine)
    _, persona_version_id = await publish_persona(rw_engine, ids.tenant_id, "asha")
    billing = agent_config(ids.persona_id, instructions="Billing desk: help with one invoice.", directions=["outbound"])
    agent_version_id = await publish_agent(rw_engine, ids.tenant_id, "billing", billing)
    request = CallRequest(source="api", agent="billing", persona="asha")
    prepared = await prepare_call(rw_engine, outbound(ids, number_id, request), env="test", dry_run=False)
    versions = prepared.compiled.versions
    assert (versions.agent_version_id, versions.persona_version_id) == (agent_version_id, persona_version_id)
    assert prepared.decision.chosen == Chosen(
        source="request",
        rank=1,
        agent_version_id=agent_version_id,
        persona_version_id=persona_version_id,
        language="hi-IN",
    )
    assert "Billing desk: help with one invoice." in prepared.compiled.flow.role_message
    assert prepared.compiled.call.direction == "outbound"


async def test_prepare_uses_the_requested_agents_default_persona(rw_engine):
    ids, number_id = await demo(rw_engine)
    persona_id, persona_version_id = await publish_persona(rw_engine, ids.tenant_id, "asha")
    agent_version_id = await publish_agent(rw_engine, ids.tenant_id, "billing", agent_config(persona_id))
    request = CallRequest(source="api", agent="billing")
    prepared = await prepare_call(rw_engine, outbound(ids, number_id, request), env="test", dry_run=False)
    versions = prepared.compiled.versions
    assert (versions.agent_version_id, versions.persona_version_id) == (agent_version_id, persona_version_id)
    assert prepared.decision.chosen.source == "request"


async def test_a_requested_persona_without_an_agent_is_ignored_with_a_warning(rw_engine):
    ids, number_id = await demo(rw_engine)
    await publish_persona(rw_engine, ids.tenant_id, "asha")
    request = CallRequest(source="api", persona="asha")
    prepared = await prepare_call(rw_engine, outbound(ids, number_id, request), env="test", dry_run=False)
    versions = prepared.compiled.versions
    assert (versions.agent_version_id, versions.persona_version_id) == (ids.agent_version_id, ids.persona_version_id)
    assert (prepared.decision.chosen.source, prepared.decision.chosen.rank) == ("tenant_default", 5)
    assert prepared.decision.warnings == ["persona_without_agent"]


@pytest.mark.parametrize("request_", [None, CallRequest(source="api")], ids=["no-request", "empty-request"])
async def test_prepare_without_a_request_agent_uses_the_tenant_default(rw_engine, request_):
    ids, number_id = await demo(rw_engine)
    prepared = await prepare_call(rw_engine, outbound(ids, number_id, request_), env="test", dry_run=False)
    assert prepared.decision.chosen == Chosen(
        source="tenant_default",
        rank=5,
        agent_version_id=ids.agent_version_id,
        persona_version_id=ids.persona_version_id,
        language="hi-IN",
    )


async def test_prepare_refuses_an_unknown_or_unpublished_requested_agent(pg, rw_engine):
    ids, number_id = await demo(rw_engine)
    await publish_agent(rw_engine, ids.tenant_id, "billing", agent_config(ids.persona_id))
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        su.execute("update app.agents set current_version_id = null where slug = 'billing'")
    for request, message in (
        (CallRequest(source="api", agent="nobody"), "agent nobody is not published"),
        (CallRequest(source="api", agent="billing"), "agent billing is not published"),
        (CallRequest(source="api", persona="nobody"), "persona nobody is not published"),
    ):
        with pytest.raises(PrepareRefused, match=message):
            await prepare_call(rw_engine, outbound(ids, number_id, request), env="test", dry_run=False)


async def test_prepare_refuses_an_agent_without_the_call_direction(rw_engine):
    ids, number_id = await demo(rw_engine)
    await publish_agent(rw_engine, ids.tenant_id, "desk", agent_config(ids.persona_id, directions=["inbound"]))
    request = CallRequest(source="api", agent="desk")
    with pytest.raises(PrepareRefused, match="agent desk does not take outbound calls"):
        await prepare_call(rw_engine, outbound(ids, number_id, request), env="test", dry_run=False)
    prepared = await prepare_call(rw_engine, setup(ids, number_id, request=request), env="test", dry_run=False)
    assert prepared.compiled.call.direction == "inbound"


async def test_find_published_agent_ignores_archived_agents(rw_engine):
    ids, _ = await demo(rw_engine)
    config = agent_config(ids.persona_id)
    await publish_agent(rw_engine, ids.tenant_id, "old", config, archived=True)
    version_id = await publish_agent(rw_engine, ids.tenant_id, "billing", config)
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        assert await find_published_agent(conn, "old") is None
        found = await find_published_agent(conn, "billing")
        assert await find_published_persona(conn, "starter") == PublishedPersona(
            ids.persona_version_id, starter_persona("hi-IN")
        )
    assert found is not None
    assert (found.name, found.version_id, found.config) == ("Billing", version_id, config)


async def test_prepare_compiles_a_draft_for_preview(rw_engine):
    ids, number_id = await demo(rw_engine)
    draft = agent_config(ids.persona_id, instructions="Draft desk: answer one question.").model_dump(mode="json")
    created = await configs.create(
        rw_engine, ids.tenant_id, "agent", slug="desk", name="Desk", config=draft, actor=SYSTEM
    )
    request = CallRequest(source="api", agent="desk")
    inputs = setup(ids, number_id, request=request, agent_draft_revision=created.revision)
    prepared = await prepare_call(rw_engine, inputs, env="test", dry_run=True)
    versions = prepared.compiled.versions
    assert (versions.agent_version_id, versions.agent_draft_revision, versions.persona_version_id) == (
        None,
        1,
        ids.persona_version_id,
    )
    assert "Draft desk: answer one question." in prepared.compiled.flow.role_message
    assert (prepared.decision.chosen.source, prepared.decision.chosen.agent_version_id) == ("request", None)
    with pytest.raises(PrepareRefused, match="^a draft call needs an agent$"):
        await prepare_call(rw_engine, setup(ids, number_id, agent_draft_revision=1), env="test", dry_run=True)


async def test_draft_with_a_stale_revision_is_refused(rw_engine):
    ids, number_id = await demo(rw_engine)
    draft = agent_config(ids.persona_id).model_dump(mode="json")
    created = await configs.create(
        rw_engine, ids.tenant_id, "agent", slug="desk", name="Desk", config=draft, actor=SYSTEM
    )
    await configs.put_draft(rw_engine, ids.tenant_id, "agent", created.id, if_match=1, config=draft, actor=SYSTEM)
    inputs = setup(ids, number_id, request=CallRequest(source="api", agent="desk"), agent_draft_revision=1)
    with pytest.raises(PrepareRefused, match="^agent desk draft is at revision 2$"):
        await prepare_call(rw_engine, inputs, env="test", dry_run=True)
    missing = setup(ids, number_id, request=CallRequest(source="api", agent="nobody"), agent_draft_revision=1)
    with pytest.raises(PrepareRefused, match="^agent nobody does not exist$"):
        await prepare_call(rw_engine, missing, env="test", dry_run=True)


async def test_callee_fixtures_are_preview_only(rw_engine):
    ids, number_id = await demo(rw_engine)
    fixture = CalleeContext(source="upload", contact_id=new_id(), name="Asha Verma", first_name="Asha")
    inputs = setup(ids, number_id, callee_fixture=fixture)
    with pytest.raises(PrepareRefused, match="^callee fixtures are preview-only$"):
        await prepare_call(rw_engine, inputs, env="test", dry_run=False)
    prepared = await prepare_call(rw_engine, inputs, env="test", dry_run=True)
    assert prepared.callee == fixture
    assert prepared.compiled.flow.initial_node == "main"
    assert config_hash(setup(ids, number_id)) == config_hash(setup(ids, number_id, callee_fixture=None))


async def test_request_variables_reach_vars(rw_engine):
    ids, number_id = await demo(rw_engine)
    config = agent_config(
        ids.persona_id,
        post_identity_context="Plan {{ vars.plan }}.",
        variables=[{"key": "plan", "type": "string", "default": "basic"}],
        identity={"check": "name_confirm"},
    )
    await publish_agent(rw_engine, ids.tenant_id, "plans", config)
    fixture = CalleeContext(
        source="upload", contact_id=new_id(), name="Asha Verma", first_name="Asha", language="hi-IN"
    )
    request = CallRequest(source="api", agent="plans", variables={"plan": "gold"})
    inputs = setup(ids, number_id, request=request, callee_fixture=fixture)
    prepared = await prepare_call(rw_engine, inputs, env="test", dry_run=True)
    main = prepared.compiled.flow.nodes["main"]
    assert any("Plan gold." in message.content for message in main.task_messages)
    plain = await prepare_call(
        rw_engine,
        inputs.model_copy(update={"request": CallRequest(source="api", agent="plans")}),
        env="test",
        dry_run=True,
    )
    assert any("Plan basic." in message.content for message in plain.compiled.flow.nodes["main"].task_messages)


async def test_tenant_timezone_and_escalation_phrases_reach_compile(pg, rw_engine):
    ids, number_id = await demo(rw_engine)
    await publish_agent(
        rw_engine, ids.tenant_id, "clock", agent_config(ids.persona_id, instructions="It is {{ system.now }}.")
    )
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        su.execute(
            "update app.tenants set timezone = 'America/New_York',"
            ' settings = settings || \'{"escalation_phrases": {"hi-IN": ["doctor bulao"]}}\'::jsonb'
        )
    inputs = setup(ids, number_id, request=CallRequest(source="api", agent="clock"))
    compiled = (await prepare_call(rw_engine, inputs, env="test", dry_run=False)).compiled
    assert "It is 2026-09-28 06:00." in compiled.flow.role_message
    assert compiled.policies.escalation.phrases["hi-IN"][-1] == "doctor bulao"


async def test_persona_without_the_language_falls_back_with_a_warning(rw_engine):
    ids, number_id = await demo(rw_engine)
    await publish_persona(rw_engine, ids.tenant_id, "english", locale="en-IN")
    request = CallRequest(source="api", agent="starter", persona="english")
    prepared = await prepare_call(rw_engine, setup(ids, number_id, request=request), env="test", dry_run=False)
    assert prepared.compiled.versions.persona_version_id == ids.persona_version_id
    assert prepared.decision.chosen.persona_version_id == ids.persona_version_id
    assert prepared.decision.warnings == ["persona_language_fallback"]


def web(ids: TenantIds, request: CallRequest) -> CallSetupInputs:
    return CallSetupInputs(
        tenant_id=ids.tenant_id,
        direction="web",
        call_id=CALL_ID,
        request=request,
        is_test=True,
        now=NOW,
        lookup_budget_ms=1500,
        retries=0,
    )


async def test_web_call_takes_faults_from_its_request(rw_engine):
    ids, _ = await demo(rw_engine)
    request = CallRequest(source="test_call", faults=Faults(llm_ttft_delay_s=2))
    prepared = await prepare_call(rw_engine, web(ids, request), env="test", dry_run=False)
    assert prepared.compiled.policies.faults is not None
    assert prepared.compiled.policies.faults.llm_ttft_delay_s == 2


async def test_web_call_drops_faults_when_not_allowed(rw_engine):
    ids, _ = await demo(rw_engine)
    request = CallRequest(source="test_call", faults=Faults(llm_ttft_delay_s=2))
    prepared = await prepare_call(rw_engine, web(ids, request), env="staging", dry_run=False)
    assert prepared.compiled.policies.faults is None
    assert "faults_refused" in prepared.decision.warnings


async def test_web_call_faults_need_a_test_call(rw_engine):
    ids, _ = await demo(rw_engine)
    request = CallRequest(source="test_call", faults=Faults(llm_ttft_delay_s=2))
    inputs = web(ids, request).model_copy(update={"is_test": False})
    prepared = await prepare_call(rw_engine, inputs, env="test", dry_run=False)
    assert prepared.compiled.policies.faults is None
    assert "faults_refused" in prepared.decision.warnings


# --- Task 12: resolve the callee, route, persist contacts -----------------------------------------------------------

CALLER = "+919000000002"
LOOKUP_MATCH = {"found": True, "contact": {"external_id": "L1", "name": "Lookup Person", "attributes": {}}}


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


async def agent_id_of(engine, ids: TenantIds, slug: str) -> UUID:
    async with tenant_tx(engine, ids.tenant_id) as conn:
        agent_id = await conn.scalar(select(Agent.id).where(Agent.slug == slug))
    assert agent_id is not None
    return agent_id


async def premium_world(engine) -> tuple[TenantIds, UUID, UUID]:
    """Gate on, `segment` declared, a published `premium` agent and a rule sending premium callers to it."""
    ids, number_id = await demo(engine)
    await gate_on(engine, ids.tenant_id)
    await declare(engine, ids.tenant_id, "segment", prompt_visible=True)
    premium_version = await publish_agent(engine, ids.tenant_id, "premium", agent_config(ids.persona_id))
    await add_rule(engine, ids.tenant_id, premium_rule(), await agent_id_of(engine, ids, "premium"))
    return ids, number_id, premium_version


async def test_inbound_known_caller_routes_by_rule(rw_engine):
    ids, number_id, premium_version = await premium_world(rw_engine)
    contact_id = await upload(rw_engine, ids.tenant_id, CALLER, external_id="E1", attributes={"segment": "premium"})
    prepared = await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)
    chosen = prepared.decision.chosen
    assert (chosen.source, chosen.rank, chosen.agent_version_id) == ("rule", 3, premium_version)
    assert (prepared.callee.source, prepared.callee.contact_id) == ("upload", contact_id)
    assert prepared.compiled.call.contact_id == contact_id
    assert prepared.decision.ruleset_version == prepared.compiled.versions.ruleset_version == 1
    assert prepared.decision.lookup == LookupTrace(outcome="not_configured")
    assert [c.id for c in await contacts(rw_engine, ids.tenant_id)] == [contact_id]


async def test_inbound_unknown_caller_gets_a_placeholder(rw_engine):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    first = await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)
    [row] = await contacts(rw_engine, ids.tenant_id)
    assert (row.source, row.phone_e164, first.callee.contact_id, first.callee.source) == (
        "unknown",
        CALLER,
        row.id,
        "none",
    )
    again = await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)
    assert again.callee.contact_id == row.id
    assert len(await contacts(rw_engine, ids.tenant_id)) == 1
    assert first.compiled.flow.initial_node == "main"


async def test_gate_off_writes_no_contact_and_skips_lookup(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await configure_lookup(rw_engine, ids.tenant_id)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(PINNED_URL).respond(200, json=LOOKUP_MATCH)
        prepared = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=False, lookup=lookup_client(http)
        )
    assert (route.call_count, await contacts(rw_engine, ids.tenant_id)) == (0, [])
    assert prepared.decision.lookup == LookupTrace(outcome="not_configured")
    assert prepared.callee == CalleeContext()


async def test_lookup_match_is_upserted_with_declared_attributes_only(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await declare(rw_engine, ids.tenant_id, "segment", prompt_visible=True)
    await configure_lookup(rw_engine, ids.tenant_id)
    match = {"found": True, "contact": {"external_id": "L1", "name": "Lookup Person"}}
    match["contact"]["attributes"] = {"segment": "premium", "favourite": "tea"}
    with respx.mock() as mock:
        mock.post(PINNED_URL).respond(200, json=match)
        prepared = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=False, lookup=lookup_client(http)
        )
    [row] = await contacts(rw_engine, ids.tenant_id)
    assert (row.source, row.external_id, row.name, row.attributes) == (
        "lookup",
        "L1",
        "Lookup Person",
        {"segment": "premium"},
    )
    callee = prepared.callee
    assert (callee.source, callee.contact_id, callee.lookup_outcome) == ("lookup", row.id, "matched")
    assert callee.attributes == {"segment": "premium", "favourite": "tea"}
    lookup = prepared.decision.lookup
    assert lookup is not None and (lookup.outcome, lookup.http_status, lookup.attempt) == ("matched", 200, 1)


async def test_lookup_override_routes_rank_2(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    checkin = await publish_agent(rw_engine, ids.tenant_id, "checkin", agent_config(ids.persona_id))
    with respx.mock() as mock:
        mock.post(PINNED_URL).respond(200, json=LOOKUP_MATCH | {"routing": {"agent": "checkin"}})
        prepared = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=False, lookup=lookup_client(http)
        )
    chosen, override = prepared.decision.chosen, prepared.decision.override
    assert (chosen.source, chosen.rank, chosen.agent_version_id) == ("lookup_override", 2, checkin)
    assert override is not None and (override.requested, override.applied) == ({"agent": "checkin"}, True)
    assert prepared.compiled.versions.agent_version_id == checkin


async def test_lookup_hang_fault_reaches_default_within_budget(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    await set_test_faults(rw_engine, ids, number_id, {"lookup_hang": True})
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(PINNED_URL).respond(200, json=LOOKUP_MATCH)
        started = time.monotonic()
        prepared = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=False, lookup=lookup_client(http)
        )
        elapsed = time.monotonic() - started
    assert elapsed < 1.6
    assert route.call_count == 0
    lookup = prepared.decision.lookup
    assert lookup is not None and lookup.outcome == "timeout"
    assert (prepared.decision.chosen.source, prepared.callee.source) == ("tenant_default", "none")
    [placeholder] = await contacts(rw_engine, ids.tenant_id)
    assert prepared.callee.contact_id == placeholder.id


async def test_lookup_hang_is_ignored_where_faults_are_refused(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    await set_test_faults(rw_engine, ids, number_id, {"lookup_hang": True})
    with respx.mock() as mock:
        mock.post(PINNED_URL).respond(200, json=LOOKUP_MATCH)
        prepared = await prepare_call(
            rw_engine, setup(ids, number_id), env="prod", dry_run=False, lookup=lookup_client(http)
        )
    lookup = prepared.decision.lookup
    assert lookup is not None and lookup.outcome == "matched"
    assert "faults_refused" in prepared.decision.warnings


async def test_ambiguous_lookup_leaves_contact_id_null_and_lists_candidates(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    candidates = [{"external_id": "L1", "name": "Asha Verma"}, {"external_id": "L2", "name": "Ravi Verma"}]
    with respx.mock() as mock:
        mock.post(PINNED_URL).respond(200, json={"found": True, "candidates": candidates})
        prepared = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=False, lookup=lookup_client(http)
        )
    rows = {row.external_id: row.id for row in await contacts(rw_engine, ids.tenant_id)}
    callee = prepared.callee
    assert (callee.ambiguous, callee.contact_id, callee.source) == (True, None, "lookup")
    assert [c.contact_id for c in callee.candidates] == [rows["L1"], rows["L2"]]
    assert set(rows) == {"L1", "L2"}
    assert [c.contact_id for c in prepared.decision.candidates] == [rows["L1"], rows["L2"]]
    assert prepared.compiled.call.contact_id is None
    assert prepared.compiled.call.candidates == [rows["L1"], rows["L2"]]
    assert prepared.compiled.flow.initial_node == "verify_identity"


async def test_ambiguous_lookup_in_a_dry_run_shows_unsaved_candidates(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    candidates = [{"external_id": "L1", "name": "Asha Verma"}, {"external_id": "L2", "name": "Ravi Verma"}]
    with respx.mock() as mock:
        mock.post(PINNED_URL).respond(200, json={"found": True, "candidates": candidates})
        prepared = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=True, lookup=lookup_client(http)
        )
    assert [c.contact_id for c in prepared.callee.candidates] == [None, None]
    assert [c.contact_id for c in prepared.decision.candidates] == [None, None]
    assert await contacts(rw_engine, ids.tenant_id) == []


async def test_test_call_never_looks_up_or_routes(rw_engine, http):
    ids, number_id, _ = await premium_world(rw_engine)
    await upload(rw_engine, ids.tenant_id, CALLER, external_id="E1", attributes={"segment": "premium"})
    await configure_lookup(rw_engine, ids.tenant_id)
    before = await contacts(rw_engine, ids.tenant_id)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(PINNED_URL).respond(200, json=LOOKUP_MATCH)
        prepared = await prepare_call(
            rw_engine,
            web(ids, CallRequest(source="test_call", agent="starter")),
            env="test",
            dry_run=False,
            lookup=lookup_client(http),
        )
    assert route.call_count == 0
    assert (prepared.decision.chosen.rank, prepared.decision.chosen.source) == (1, "request")
    assert prepared.decision.rules == []
    assert await contacts(rw_engine, ids.tenant_id) == before
    assert prepared.callee == CalleeContext()


async def test_outbound_named_contact_is_explicit(rw_engine):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await upload(rw_engine, ids.tenant_id, CALLER, external_id="E1", name="Asha Verma")
    named = await upload(rw_engine, ids.tenant_id, CALLER, external_id="E2", name="Ravi Verma")
    request = CallRequest(source="api", contact_external_id="E2")
    prepared = await prepare_call(rw_engine, outbound(ids, number_id, request), env="test", dry_run=False)
    callee = prepared.callee
    assert (callee.source, callee.contact_id, callee.ambiguous, callee.name) == ("upload", named, False, "Ravi Verma")
    shared = await prepare_call(rw_engine, outbound(ids, number_id, None), env="test", dry_run=False)
    assert (shared.callee.ambiguous, len(shared.callee.candidates)) == (True, 2)


async def test_declared_attribute_without_flags_never_reaches_the_plan(rw_engine):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await declare(rw_engine, ids.tenant_id, "tier", prompt_visible=True)
    await declare(rw_engine, ids.tenant_id, "diagnosis", sensitive=True)
    await declare(rw_engine, ids.tenant_id, "internal_code")
    await upload(
        rw_engine,
        ids.tenant_id,
        CALLER,
        external_id="E1",
        name="Asha Verma",
        attributes={"tier": "gold", "diagnosis": "flu", "internal_code": "ZZ-SECRET-41"},
    )
    context = "Tier {{ contact.attributes.tier }}; {{ contact.attributes.diagnosis }}; "
    context += "code {{ contact.attributes.internal_code }}."
    config = agent_config(ids.persona_id, identity={"check": "name_confirm"}, post_identity_context=context)
    await publish_agent(rw_engine, ids.tenant_id, "gate", config)
    request = CallRequest(source="api", agent="gate")
    prepared = await prepare_call(rw_engine, setup(ids, number_id, request=request), env="test", dry_run=False)
    plan = prepared.compiled.model_dump_json()
    assert "Tier gold; flu; code ." in plan
    assert "ZZ-SECRET-41" not in plan


async def test_number_default_agent_is_rank_4(rw_engine):
    ids, number_id = await demo(rw_engine)
    desk = await publish_agent(rw_engine, ids.tenant_id, "desk", agent_config(ids.persona_id))
    await set_number_default(rw_engine, ids.tenant_id, number_id, await agent_id_of(rw_engine, ids, "desk"))
    prepared = await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)
    chosen = prepared.decision.chosen
    assert (chosen.source, chosen.rank, chosen.agent_version_id) == ("number_default", 4, desk)
    outbound_call = await prepare_call(rw_engine, outbound(ids, number_id, None), env="test", dry_run=False)
    assert outbound_call.decision.chosen.source == "tenant_default"


async def test_a_held_phone_lock_leaves_the_call_without_a_contact(rw_engine):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    held, release = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        async with tenant_tx(rw_engine, ids.tenant_id) as conn:
            await lock_phone(conn, ids.tenant_id, CALLER)
            held.set()
            await release.wait()

    holder = asyncio.create_task(hold())
    await held.wait()
    try:
        prepared = await prepare_call(rw_engine, setup(ids, number_id), env="test", dry_run=False)
    finally:
        release.set()
        await holder
    assert (prepared.callee.contact_id, prepared.decision.chosen.source) == (None, "tenant_default")
    assert "contact_persist_failed" in prepared.decision.warnings
    assert await contacts(rw_engine, ids.tenant_id) == []


async def test_routed_preview_equals_the_persisted_decision(rw_engine, http):
    ids, number_id, _ = await premium_world(rw_engine)
    await configure_lookup(rw_engine, ids.tenant_id)
    match = {"found": True, "contact": {"external_id": "L1", "name": "Lookup Person"}}
    match["contact"]["attributes"] = {"segment": "premium"}
    with respx.mock() as mock:
        mock.post(PINNED_URL).respond(200, json=match)
        preview = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=True, lookup=lookup_client(http)
        )
        persisted = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=False, lookup=lookup_client(http)
        )
    assert preview.decision.chosen.source == "rule"
    assert comparable(preview.decision) == comparable(persisted.decision)


async def test_an_unstorable_candidate_drops_the_gate_instead_of_the_call(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    candidates = [{"external_id": "L1", "name": "Asha Verma"}, {"external_id": "L\u0001", "name": "Ravi Verma"}]
    with respx.mock() as mock:
        mock.post(PINNED_URL).respond(200, json={"found": True, "candidates": candidates} | SENTINEL_VARS)
        prepared = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=False, lookup=lookup_client(http)
        )
    assert_unknown_callee(prepared, "Asha", "Ravi")
    assert {"lookup_contact_not_stored", "candidates_not_stored"} <= set(prepared.decision.warnings)
    assert [row.external_id for row in await contacts(rw_engine, ids.tenant_id)] == ["L1"]


def assert_unknown_callee(prepared, *names: str) -> None:
    """The gate dropped: the call goes ahead as an unknown caller, with nothing of any candidate in it (§8.5)."""
    callee = prepared.callee
    assert (callee.source, callee.ambiguous, callee.candidates, callee.contact_id) == ("none", False, [], None)
    assert (callee.name, callee.first_name, callee.external_id, callee.attributes, callee.language) == (
        None,
        None,
        None,
        {},
        None,
    )
    assert (callee.lookup_outcome, callee.variables) == ("ambiguous", {})
    assert (prepared.compiled.flow.initial_node, prepared.compiled.call.candidates) == ("main", [])
    plan = prepared.compiled.model_dump_json()
    assert not [name for name in (*names, SENTINEL) if name in plan]


SENTINEL = "SentinelVarValue"
SENTINEL_VARS = {"variables": {"care_note": SENTINEL}}
AMBIGUOUS = {"found": True, "candidates": [{"external_id": "L1", "name": "Asha Verma"}], **SENTINEL_VARS}
AMBIGUOUS["candidates"].append({"external_id": "L2", "name": "Ravi Verma"})


async def hold_phone(engine, tenant_id: UUID, phone: str) -> tuple[asyncio.Task[None], asyncio.Event]:
    held, release = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        async with tenant_tx(engine, tenant_id) as conn:
            await lock_phone(conn, tenant_id, phone)
            held.set()
            await release.wait()

    holder = asyncio.create_task(hold())
    await held.wait()
    return holder, release


async def test_a_held_lock_on_an_ambiguous_lookup_drops_the_gate(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    holder, release = await hold_phone(rw_engine, ids.tenant_id, CALLER)
    try:
        with respx.mock() as mock:
            mock.post(PINNED_URL).respond(200, json=AMBIGUOUS)
            prepared = await prepare_call(
                rw_engine, setup(ids, number_id), env="test", dry_run=False, lookup=lookup_client(http)
            )
    finally:
        release.set()
        await holder
    assert_unknown_callee(prepared, "Asha", "Ravi")
    assert {"contact_persist_failed", "candidates_not_stored"} <= set(prepared.decision.warnings)
    assert await contacts(rw_engine, ids.tenant_id) == []


async def test_external_id_less_candidates_are_not_stored(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    existing = await upload(rw_engine, ids.tenant_id, CALLER, name="Kept Name")
    candidates = [{"name": "Asha Verma"}, {"name": "Ravi Verma"}]
    with respx.mock() as mock:
        mock.post(PINNED_URL).respond(200, json={"found": True, "candidates": candidates})
        prepared = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=False, lookup=lookup_client(http)
        )
    assert_unknown_callee(prepared, "Asha", "Ravi")
    [row] = await contacts(rw_engine, ids.tenant_id)
    assert (row.id, row.name, row.source) == (existing, "Kept Name", "csv")


async def test_contact_writes_are_bounded_on_the_answer_path(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    await set_test_faults(rw_engine, ids, number_id, {"lookup_hang": True})
    holder, release = await hold_phone(rw_engine, ids.tenant_id, CALLER)
    try:
        started = time.monotonic()
        prepared = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=False, lookup=lookup_client(http)
        )
        elapsed = time.monotonic() - started
    finally:
        release.set()
        await holder
    assert elapsed < 1.8
    assert (prepared.callee.contact_id, prepared.decision.chosen.source) == (None, "tenant_default")
    assert "contact_persist_failed" in prepared.decision.warnings


async def test_dial_contact_writes_are_bounded(rw_engine, monkeypatch):
    monkeypatch.setattr("kahiye.callsetup.prepare.DIAL_WRITE_BY_S", 0.5)
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    holder, release = await hold_phone(rw_engine, ids.tenant_id, CALLER)
    try:
        started = time.monotonic()
        prepared = await asyncio.wait_for(
            prepare_call(rw_engine, outbound(ids, number_id, None), env="test", dry_run=False), 5
        )
        elapsed = time.monotonic() - started
    finally:
        release.set()
        await holder
    assert elapsed < 2
    assert prepared.callee.contact_id is None
    assert "contact_persist_failed" in prepared.decision.warnings


async def test_a_retried_dial_lookup_still_stores_the_contact(rw_engine, http, monkeypatch):
    """The dial's write bound runs from the start of the write, not from prepare entry (the lookup may retry)."""
    monkeypatch.setattr("kahiye.callsetup.prepare.DIAL_WRITE_BY_S", 0.5)
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    answers = iter([httpx.Response(503), httpx.Response(200, json=LOOKUP_MATCH)])

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.4)
        return next(answers)

    with respx.mock() as mock:
        route = mock.post(PINNED_URL).mock(side_effect=slow)
        prepared = await prepare_call(
            rw_engine, outbound(ids, number_id, None), env="test", dry_run=False, lookup=lookup_client(http)
        )
    assert route.call_count == 2
    assert "contact_persist_failed" not in prepared.decision.warnings
    [row] = await contacts(rw_engine, ids.tenant_id)
    assert (row.external_id, prepared.callee.contact_id) == ("L1", row.id)


async def test_a_lookup_match_without_external_id_uses_the_uploaded_contact(rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    existing = await upload(rw_engine, ids.tenant_id, CALLER, name="Kept Name")
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        await conn.execute(update(Contact).where(Contact.id == existing).values(calls_count=3))
    match = {"found": True, "contact": {"name": "Lookup Person"}}
    with respx.mock() as mock:
        mock.post(PINNED_URL).respond(200, json=match)
        prepared = await prepare_call(
            rw_engine, setup(ids, number_id), env="test", dry_run=False, lookup=lookup_client(http)
        )
    assert (prepared.callee.source, prepared.callee.contact_id) == ("both", existing)
    assert prepared.decision.inputs_preview["contact.calls_count"] == 3
    [row] = await contacts(rw_engine, ids.tenant_id)
    assert (row.id, row.name) == (existing, "Lookup Person")


async def refused_without_side_effects(rw_engine, http, ids: TenantIds, inputs: CallSetupInputs, match: str) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(PINNED_URL).respond(200, json=LOOKUP_MATCH)
        with pytest.raises(PrepareRefused, match=match):
            await prepare_call(rw_engine, inputs, env="test", dry_run=False, lookup=lookup_client(http))
    assert (route.call_count, await contacts(rw_engine, ids.tenant_id)) == (0, [])


async def test_an_unpublished_explicit_persona_never_looks_up_or_writes(pg, rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    await publish_agent(rw_engine, ids.tenant_id, "billing", agent_config(ids.persona_id))
    await publish_persona(rw_engine, ids.tenant_id, "asha")
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        su.execute("update app.personas set current_version_id = null where slug = 'asha'")
    request = CallRequest(source="api", agent="billing", persona="asha")
    await refused_without_side_effects(
        rw_engine, http, ids, outbound(ids, number_id, request), "persona asha is not published"
    )


async def test_a_refused_request_agent_never_looks_up_or_writes(pg, rw_engine, http):
    ids, number_id = await demo(rw_engine)
    await gate_on(rw_engine, ids.tenant_id)
    await configure_lookup(rw_engine, ids.tenant_id)
    await publish_agent(rw_engine, ids.tenant_id, "billing", agent_config(ids.persona_id))
    await publish_agent(rw_engine, ids.tenant_id, "desk", agent_config(ids.persona_id, directions=["inbound"]))
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        su.execute("update app.agents set current_version_id = null where slug = 'billing'")
    for agent, message in (
        ("nobody", "agent nobody is not published"),
        ("billing", "agent billing is not published"),
        ("desk", "agent desk does not take outbound calls"),
    ):
        request = CallRequest(source="api", agent=agent)
        await refused_without_side_effects(rw_engine, http, ids, outbound(ids, number_id, request), message)
