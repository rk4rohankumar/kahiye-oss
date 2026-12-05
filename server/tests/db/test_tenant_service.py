import pytest
from sqlalchemy import select, text, update

from kahiye.contracts import AgentConfig, PersonaConfig, TurnProfile, TurnProfileRef, config_hash
from kahiye.core.db import tenant_tx
from kahiye.core.models.config import Agent, AgentVersion, Persona, PersonaVersion
from kahiye.core.models.platform import PlatformSettingsRow
from kahiye.core.models.tenancy import Tenant
from kahiye.tenants.service import ReservedSlug, TenantExists, create_tenant, find_tenant_id
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import STARTER_SLUG


async def create(engine, slug="acme", *, internal=False, tenant_settings=None):
    return await create_tenant(
        engine,
        slug=slug,
        legal_name=f"{slug} Pvt Ltd",
        sector="bfsi",
        timezone="Asia/Dubai",
        default_locale="hi-IN",
        internal=internal,
        tenant_settings=tenant_settings or TenantSettings(),
    )


async def test_create_tenant_publishes_starter_persona_and_agent_v1(rw_engine):
    ids = await create(rw_engine)
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        tenant = (await conn.execute(select(Tenant))).one()
        persona = (await conn.execute(select(Persona))).one()
        agent = (await conn.execute(select(Agent))).one()
        [persona_version] = (await conn.execute(select(PersonaVersion))).all()
        [agent_version] = (await conn.execute(select(AgentVersion))).all()

    assert (tenant.id, tenant.slug, tenant.legal_name, tenant.sector, tenant.timezone) == (
        ids.tenant_id,
        "acme",
        "acme Pvt Ltd",
        "bfsi",
        "Asia/Dubai",
    )
    assert (tenant.default_agent_id, tenant.default_locale) == (ids.agent_id, "hi-IN")
    assert (tenant.status, tenant.telemarketer_mode, tenant.india_only_processing, tenant.internal) == (
        "active",
        "tenant_is_tm",
        True,
        False,
    )
    assert (tenant.ruleset_version, tenant.settings) == (0, TenantSettings().model_dump(mode="json"))
    assert (persona.id, persona.slug, persona.revision, persona.current_version_id) == (
        ids.persona_id,
        STARTER_SLUG,
        1,
        ids.persona_version_id,
    )
    assert (agent.id, agent.slug, agent.revision, agent.current_version_id) == (
        ids.agent_id,
        STARTER_SLUG,
        1,
        ids.agent_version_id,
    )
    assert (persona_version.id, persona_version.version_no, persona_version.published_by) == (
        ids.persona_version_id,
        1,
        None,
    )
    assert (agent_version.id, agent_version.version_no, agent_version.published_by) == (
        ids.agent_version_id,
        1,
        None,
    )
    persona_config = PersonaConfig.model_validate(persona_version.config)
    agent_config = AgentConfig.model_validate(agent_version.config)
    assert persona_version.config_hash == config_hash(persona_config)
    assert agent_version.config_hash == config_hash(agent_config)
    assert (persona.draft_config, agent.draft_config) == (persona_version.config, agent_version.config)
    assert agent_config.directions == ["inbound", "outbound"]
    assert agent_config.default_persona_id == ids.persona_id
    assert persona_config.languages == agent_config.languages.allowed == ["hi-IN"]


async def test_create_tenant_uses_the_platform_default_turn_profile(rw_engine):
    pstn_b = {"name": "pstn_b", "version": 1}
    async with rw_engine.begin() as conn:
        await conn.execute(update(PlatformSettingsRow).values(default_turn_profile=pstn_b))
    ids = await create(rw_engine)
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        config = (await conn.execute(select(AgentVersion.config))).scalar_one()
    assert AgentConfig.model_validate(config).turn_profile == TurnProfileRef.model_validate(pstn_b)


async def test_create_tenant_rejects_a_duplicate_slug(rw_engine):
    await create(rw_engine)
    with pytest.raises(TenantExists, match="acme"):
        await create(rw_engine)
    async with rw_engine.connect() as conn:
        assert len((await conn.execute(text("select * from platform.list_tenants()"))).all()) == 1


async def test_create_tenant_refuses_a_reserved_slug(rw_engine):
    with pytest.raises(ReservedSlug, match="account"):
        await create(rw_engine, "account")
    async with rw_engine.connect() as conn:
        assert (await conn.execute(text("select * from platform.list_tenants()"))).all() == []


async def test_internal_tenant_gets_personal_data_enabled(rw_engine):
    internal = await create(rw_engine, "demo", internal=True)
    opted_out = await create(
        rw_engine, "ops", internal=True, tenant_settings=TenantSettings(personal_data_enabled=False)
    )
    external = await create(rw_engine, "acme")
    for ids, expected in ((internal, (True, True)), (opted_out, (True, False)), (external, (False, False))):
        async with tenant_tx(rw_engine, ids.tenant_id) as conn:
            tenant = (await conn.execute(select(Tenant.internal, Tenant.settings))).one()
        assert (tenant.internal, tenant.settings["personal_data_enabled"]) == expected


async def test_find_tenant_id_by_slug_across_tenants(rw_engine):
    acme = await create(rw_engine, "acme")
    demo = await create(rw_engine, "demo")
    assert await find_tenant_id(rw_engine, "acme") == acme.tenant_id
    assert await find_tenant_id(rw_engine, "demo") == demo.tenant_id
    assert await find_tenant_id(rw_engine, "missing") is None


async def test_every_turn_profile_row_validates_as_turn_profile(rw_engine):
    async with rw_engine.connect() as conn:
        rows = (await conn.execute(text("select name, version, config from app.turn_profiles"))).all()
    assert {(row.name, row.version) for row in rows} == {("pstn_a", 1), ("pstn_b", 1), ("pstn_c", 1), ("pstn_v1", 1)}
    for row in rows:
        profile = TurnProfile.model_validate(row.config)
        assert (profile.name, profile.version) == (row.name, row.version)
