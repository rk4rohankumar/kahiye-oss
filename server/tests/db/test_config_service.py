import asyncio
from collections.abc import AsyncIterator
from typing import Any

import procrastinate
import psycopg
import pytest
from factories import insert_phone_number
from psycopg import sql
from sqlalchemy import select

from kahiye.compiler import load_platform_texts
from kahiye.contracts import AgentConfig, TurnProfileRef, config_hash
from kahiye.core.audit import SYSTEM, Actor
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import AgentVersion, PersonaVersion
from kahiye.jobs import app as jobs_app
from kahiye.tenants import configs
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import starter_agent, starter_persona

PLATFORM = load_platform_texts()
KEY_ID = new_id()
ACTOR = Actor("api_key", KEY_ID)
PSTN_C = TurnProfileRef(name="pstn_c", version=1)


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
        slug="acme",
        legal_name="Acme Pvt Ltd",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(brand={"hi-IN": "Acme"}),
    )


def persona_json(name: str = "Asha") -> dict[str, Any]:
    return starter_persona("hi-IN").model_copy(update={"display_name": name}).model_dump(mode="json")


def agent_json(persona_id, **fields: Any) -> dict[str, Any]:
    agent = starter_agent(persona_id=persona_id, locale="hi-IN", turn_profile=PSTN_C).model_dump(mode="json")
    return agent | {"directions": ["inbound"], "instructions": "Help with one billing question."} | fields


async def published_persona(rw_engine, jobs, tenant: TenantIds) -> configs.ConfigRow:
    persona = await configs.create(
        rw_engine, tenant.tenant_id, "persona", slug="asha", name="Asha", config=persona_json(), actor=SYSTEM
    )
    await configs.publish(
        rw_engine, jobs, tenant.tenant_id, "persona", persona.id, if_match=1, actor=ACTOR, platform=PLATFORM
    )
    return persona


async def publish(rw_engine, jobs, tenant: TenantIds, kind: configs.Kind, config_id, revision: int):
    return await configs.publish(
        rw_engine, jobs, tenant.tenant_id, kind, config_id, if_match=revision, actor=ACTOR, platform=PLATFORM
    )


def version_rows(pg, table: str) -> list[tuple[Any, ...]]:
    query = sql.SQL(
        "select id, version_no, config, config_hash, published_at, published_by from app.{}"
        " order by published_at, version_no"
    )
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(query.format(sql.Identifier(table))).fetchall()


async def test_create_put_publish_roundtrip(rw_engine, jobs, tenant):
    persona = await published_persona(rw_engine, jobs, tenant)
    created = await configs.create(
        rw_engine,
        tenant.tenant_id,
        "agent",
        slug="billing",
        name="Billing",
        config=agent_json(persona.id),
        actor=SYSTEM,
    )
    assert (created.slug, created.name, created.revision, created.current_version_id) == ("billing", "Billing", 1, None)
    put = await configs.put_draft(
        rw_engine,
        tenant.tenant_id,
        "agent",
        created.id,
        if_match=1,
        config=agent_json(persona.id, instructions="Help with two billing questions."),
        actor=SYSTEM,
    )
    assert (put.revision, put.draft_config["instructions"]) == (2, "Help with two billing questions.")
    outcome = await publish(rw_engine, jobs, tenant, "agent", created.id, 2)
    got = await configs.get(rw_engine, tenant.tenant_id, "agent", created.id)
    assert (got.current_version_id, got.current_version_no, outcome.version.version_no, outcome.warnings) == (
        outcome.version.id,
        1,
        1,
        [],
    )
    assert [row.slug for row in await configs.list_configs(rw_engine, tenant.tenant_id, "agent")] == [
        "billing",
        "starter",
    ]
    assert await configs.list_versions(rw_engine, tenant.tenant_id, "agent", created.id) == [outcome.version]


async def test_concurrent_drafts_one_wins_one_412(rw_engine, jobs, tenant):
    persona = await published_persona(rw_engine, jobs, tenant)

    async def put(name: str) -> configs.ConfigRow | configs.RevisionMismatch:
        try:
            return await configs.put_draft(
                rw_engine, tenant.tenant_id, "persona", persona.id, if_match=1, config=persona_json(name), actor=SYSTEM
            )
        except configs.RevisionMismatch as err:
            return err

    results = await asyncio.gather(put("Bela"), put("Chitra"))
    [won] = [r for r in results if isinstance(r, configs.ConfigRow)]
    [lost] = [r for r in results if isinstance(r, configs.RevisionMismatch)]
    assert (won.revision, lost.revision, str(lost)) == (2, 2, "the draft is at revision 2")
    got = await configs.get(rw_engine, tenant.tenant_id, "persona", persona.id)
    assert got.draft_config["display_name"] == won.draft_config["display_name"]


async def test_publish_with_a_stale_revision_is_refused(rw_engine, jobs, tenant):
    persona = await configs.create(
        rw_engine, tenant.tenant_id, "persona", slug="asha", name="Asha", config=persona_json(), actor=SYSTEM
    )
    await configs.put_draft(
        rw_engine, tenant.tenant_id, "persona", persona.id, if_match=1, config=persona_json("B"), actor=SYSTEM
    )
    with pytest.raises(configs.RevisionMismatch, match="the draft is at revision 2"):
        await publish(rw_engine, jobs, tenant, "persona", persona.id, 1)
    with pytest.raises(configs.RevisionMismatch, match="the draft is at revision 2"):
        await configs.put_draft(
            rw_engine, tenant.tenant_id, "persona", persona.id, if_match=1, config=persona_json(), actor=SYSTEM
        )
    with pytest.raises(configs.NotFound):
        await configs.put_draft(
            rw_engine, tenant.tenant_id, "persona", new_id(), if_match=1, config=persona_json(), actor=SYSTEM
        )


async def test_slug_is_unique_per_kind(rw_engine, tenant):
    with pytest.raises(configs.SlugTaken, match="slug starter is taken"):
        await configs.create(
            rw_engine, tenant.tenant_id, "persona", slug="starter", name="Again", config=persona_json(), actor=SYSTEM
        )


async def test_publish_hash_equals_config_hash_of_the_frozen_config(pg, rw_engine, jobs, tenant):
    persona = await published_persona(rw_engine, jobs, tenant)
    draft = agent_json(persona.id)
    agent = await configs.create(
        rw_engine, tenant.tenant_id, "agent", slug="billing", name="Billing", config=draft, actor=SYSTEM
    )
    outcome = await publish(rw_engine, jobs, tenant, "agent", agent.id, 1)
    frozen = AgentConfig.model_validate(draft)
    stored = [row for row in version_rows(pg, "agent_versions") if row[0] == outcome.version.id]
    assert outcome.version.config_hash == config_hash(frozen)
    assert [(row[2], row[3]) for row in stored] == [(frozen.model_dump(mode="json"), config_hash(frozen))]


async def test_version_numbers_increase_and_versions_never_change(pg, rw_engine, jobs, tenant):
    persona = await published_persona(rw_engine, jobs, tenant)
    before = version_rows(pg, "persona_versions")
    second = await configs.put_draft(
        rw_engine, tenant.tenant_id, "persona", persona.id, if_match=1, config=persona_json("Bela"), actor=SYSTEM
    )
    outcome = await publish(rw_engine, jobs, tenant, "persona", persona.id, second.revision)
    after = version_rows(pg, "persona_versions")
    assert outcome.version.version_no == 2
    assert after[: len(before)] == before
    assert [row[1] for row in after if row[2]["display_name"] in ("Asha", "Bela")] == [1, 2]


async def test_publish_rejects_an_agent_whose_persona_is_unpublished(rw_engine, jobs, tenant):
    persona = await configs.create(
        rw_engine, tenant.tenant_id, "persona", slug="asha", name="Asha", config=persona_json(), actor=SYSTEM
    )
    agent = await configs.create(
        rw_engine,
        tenant.tenant_id,
        "agent",
        slug="billing",
        name="Billing",
        config=agent_json(persona.id),
        actor=SYSTEM,
    )
    with pytest.raises(configs.PublishRejected) as caught:
        await publish(rw_engine, jobs, tenant, "agent", agent.id, 1)
    assert [(e.loc, e.type) for e in caught.value.errors] == [(("default_persona_id",), "persona_unpublished")]


async def test_persona_publish_rechecks_agents_that_use_it(rw_engine, jobs, tenant):
    persona = await published_persona(rw_engine, jobs, tenant)
    config = agent_json(persona.id, escalation={"extra_phrases": {"hi-IN": ["giraa gaye"]}})
    agent = await configs.create(
        rw_engine, tenant.tenant_id, "agent", slug="billing", name="Billing", config=config, actor=SYSTEM
    )
    await publish(rw_engine, jobs, tenant, "agent", agent.id, 1)
    greeting = persona_json() | {"greeting_style": {"hi-IN": "Namaste, giraa gaye to batayein."}}
    await configs.put_draft(
        rw_engine, tenant.tenant_id, "persona", persona.id, if_match=1, config=greeting, actor=SYSTEM
    )
    with pytest.raises(configs.PublishRejected) as caught:
        await publish(rw_engine, jobs, tenant, "persona", persona.id, 2)
    assert [(e.loc, e.type) for e in caught.value.errors] == [
        (("agents", "billing", "fixed_texts", "hi-IN", "greeting"), "detector_phrase_in_text")
    ]


async def test_persona_rollback_rechecks_agents_that_use_it(rw_engine, jobs, tenant):
    risky = persona_json() | {"greeting_style": {"hi-IN": "Namaste, giraa gaye to batayein."}}
    persona = await configs.create(
        rw_engine, tenant.tenant_id, "persona", slug="asha", name="Asha", config=risky, actor=SYSTEM
    )
    first = await publish(rw_engine, jobs, tenant, "persona", persona.id, 1)
    await configs.put_draft(
        rw_engine, tenant.tenant_id, "persona", persona.id, if_match=1, config=persona_json(), actor=SYSTEM
    )
    await publish(rw_engine, jobs, tenant, "persona", persona.id, 2)
    config = agent_json(persona.id, escalation={"extra_phrases": {"hi-IN": ["giraa gaye"]}})
    agent = await configs.create(
        rw_engine, tenant.tenant_id, "agent", slug="billing", name="Billing", config=config, actor=SYSTEM
    )
    await publish(rw_engine, jobs, tenant, "agent", agent.id, 1)
    with pytest.raises(configs.PublishRejected) as caught:
        await configs.rollback(
            rw_engine,
            tenant.tenant_id,
            "persona",
            persona.id,
            version_id=first.version.id,
            platform=PLATFORM,
            actor=SYSTEM,
        )
    assert [(e.loc, e.type) for e in caught.value.errors] == [
        (("agents", "billing", "fixed_texts", "hi-IN", "greeting"), "detector_phrase_in_text")
    ]
    current = await configs.get(rw_engine, tenant.tenant_id, "persona", persona.id)
    assert current.current_version_no == 2


async def test_publish_rejects_a_missing_turn_profile(rw_engine, jobs, tenant):
    persona = await published_persona(rw_engine, jobs, tenant)
    config = agent_json(persona.id, turn_profile={"name": "pstn_z", "version": 1})
    agent = await configs.create(
        rw_engine, tenant.tenant_id, "agent", slug="billing", name="Billing", config=config, actor=SYSTEM
    )
    with pytest.raises(configs.PublishRejected) as caught:
        await publish(rw_engine, jobs, tenant, "agent", agent.id, 1)
    assert [(e.loc, e.msg, e.type) for e in caught.value.errors] == [
        (("turn_profile",), "turn profile pstn_z v1 is not an active turn profile", "turn_profile_missing")
    ]


async def test_publish_cannot_break_the_runnable_defaults(rw_engine, jobs, tenant):
    inbound_only = agent_json(tenant.persona_id)
    await configs.put_draft(
        rw_engine, tenant.tenant_id, "agent", tenant.agent_id, if_match=1, config=inbound_only, actor=SYSTEM
    )
    with pytest.raises(configs.PublishRejected) as caught:
        await publish(rw_engine, jobs, tenant, "agent", tenant.agent_id, 2)
    assert [(e.loc, e.type, e.msg) for e in caught.value.errors] == [
        (
            ("directions",),
            "defaults_not_runnable",
            "this agent is a default and must take outbound calls; repoint the default first",
        )
    ]
    desk = await configs.create(
        rw_engine,
        tenant.tenant_id,
        "agent",
        slug="desk",
        name="Desk",
        config=agent_json(tenant.persona_id),
        actor=SYSTEM,
    )
    first = await publish(rw_engine, jobs, tenant, "agent", desk.id, 1)
    number_id = await insert_phone_number(rw_engine, tenant.tenant_id, e164="+919000000001")
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.exec_driver_sql(
            "update app.phone_numbers set inbound_default_agent_id = %(agent)s where id = %(id)s",
            {"agent": desk.id, "id": number_id},
        )
    outbound_only = agent_json(tenant.persona_id, directions=["outbound"])
    await configs.put_draft(
        rw_engine, tenant.tenant_id, "agent", desk.id, if_match=1, config=outbound_only, actor=SYSTEM
    )
    with pytest.raises(configs.PublishRejected) as caught:
        await publish(rw_engine, jobs, tenant, "agent", desk.id, 2)
    assert [e.msg for e in caught.value.errors] == [
        "this agent is a default and must take inbound calls; repoint the default first"
    ]
    both = agent_json(tenant.persona_id, directions=["inbound", "outbound"])
    await configs.put_draft(rw_engine, tenant.tenant_id, "agent", desk.id, if_match=2, config=both, actor=SYSTEM)
    await publish(rw_engine, jobs, tenant, "agent", desk.id, 3)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.exec_driver_sql("update app.tenants set default_agent_id = %(agent)s", {"agent": desk.id})
    with pytest.raises(configs.PublishRejected) as caught:
        await configs.rollback(
            rw_engine, tenant.tenant_id, "agent", desk.id, version_id=first.version.id, platform=PLATFORM, actor=SYSTEM
        )
    assert [e.msg for e in caught.value.errors] == [
        "this agent is a default and must take outbound calls; repoint the default first"
    ]


async def test_rollback_repoints_current_version(pg, rw_engine, jobs, tenant):
    persona = await published_persona(rw_engine, jobs, tenant)
    first = (await configs.get(rw_engine, tenant.tenant_id, "persona", persona.id)).current_version_id
    await configs.put_draft(
        rw_engine, tenant.tenant_id, "persona", persona.id, if_match=1, config=persona_json("Bela"), actor=SYSTEM
    )
    second = await publish(rw_engine, jobs, tenant, "persona", persona.id, 2)
    before = version_rows(pg, "persona_versions")
    assert first is not None
    back = await configs.rollback(
        rw_engine, tenant.tenant_id, "persona", persona.id, version_id=first, platform=PLATFORM, actor=SYSTEM
    )
    assert (back.current_version_id, back.current_version_no, back.revision) == (first, 1, 2)
    assert version_rows(pg, "persona_versions") == before
    with pytest.raises(configs.NotFound):
        await configs.rollback(
            rw_engine,
            tenant.tenant_id,
            "persona",
            persona.id,
            version_id=tenant.persona_version_id,
            platform=PLATFORM,
            actor=SYSTEM,
        )
    assert second.version.version_no == 2


async def test_publish_matches_create_tenant_rows(rw_engine, jobs, tenant):
    persona = (await configs.get(rw_engine, tenant.tenant_id, "persona", tenant.persona_id)).draft_config
    agent = (await configs.get(rw_engine, tenant.tenant_id, "agent", tenant.agent_id)).draft_config
    made = await configs.create(
        rw_engine, tenant.tenant_id, "persona", slug="again", name="Again", config=persona, actor=SYSTEM
    )
    again = await configs.create(
        rw_engine, tenant.tenant_id, "agent", slug="again", name="Again", config=agent, actor=SYSTEM
    )
    await publish(rw_engine, jobs, tenant, "persona", made.id, 1)
    await publish(rw_engine, jobs, tenant, "agent", again.id, 1)
    columns = (AgentVersion.version_no, AgentVersion.config, AgentVersion.config_hash, AgentVersion.published_by)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        agents = (await conn.execute(select(AgentVersion.agent_id, *columns))).all()
        personas = (
            await conn.execute(
                select(
                    PersonaVersion.persona_id,
                    PersonaVersion.version_no,
                    PersonaVersion.config,
                    PersonaVersion.config_hash,
                    PersonaVersion.published_by,
                )
            )
        ).all()
    by_agent = {row[0]: tuple(row[1:]) for row in agents}
    by_persona = {row[0]: tuple(row[1:]) for row in personas}
    assert by_agent[again.id] == by_agent[tenant.agent_id]
    assert by_persona[made.id] == by_persona[tenant.persona_id]


async def test_publish_defers_a_prerender(pg, rw_engine, jobs, tenant):
    persona = await published_persona(rw_engine, jobs, tenant)
    agent = await configs.create(
        rw_engine,
        tenant.tenant_id,
        "agent",
        slug="billing",
        name="Billing",
        config=agent_json(persona.id),
        actor=SYSTEM,
    )
    await publish(rw_engine, jobs, tenant, "agent", agent.id, 1)
    with psycopg.connect(pg.superuser_dsn) as conn:
        found = conn.execute("select task_name, queue_name, queueing_lock, args from procrastinate_jobs").fetchall()
    assert found == [
        ("audio.prerender", "audio", f"audio.prerender:{tenant.tenant_id}", {"tenant_id": str(tenant.tenant_id)})
    ]


async def test_publish_writes_an_audit_row_without_config_text(pg, rw_engine, jobs, tenant):
    persona = await published_persona(rw_engine, jobs, tenant)
    version = (await configs.get(rw_engine, tenant.tenant_id, "persona", persona.id)).current_version_id
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        digest = await conn.scalar(select(PersonaVersion.config_hash).where(PersonaVersion.id == version))
    with psycopg.connect(pg.superuser_dsn) as conn:
        found = conn.execute(
            "select actor_kind, actor_id, resource_type, resource_id, before, after from app.audit_log"
            " where action = 'config.published'"
        ).fetchall()
    assert found == [
        (
            "api_key",
            KEY_ID,
            "persona",
            str(persona.id),
            None,
            {"version_id": str(version), "version_no": 1, "config_hash": digest},
        )
    ]
    assert "Asha" not in repr(found)
