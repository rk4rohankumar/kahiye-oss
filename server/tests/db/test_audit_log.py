import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import procrastinate
import psycopg
import pytest
from factories import insert_tenant, insert_user
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from typer.testing import CliRunner

from kahiye.cli import app
from kahiye.compiler import load_platform_texts
from kahiye.core.audit import SYSTEM, Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.jobs import app as jobs_app
from kahiye.tenants import configs
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import starter_persona

PLATFORM = load_platform_texts()
runner = CliRunner()


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app_ = jobs_app.with_connector(connector)
    async with app_.open_async():
        yield app_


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


async def published_twice(rw_engine, jobs, tenant, actor) -> configs.ConfigRow:
    persona = await configs.create(
        rw_engine, tenant.tenant_id, "persona", slug="asha", name="Asha", config=persona_json(), actor=actor
    )
    await configs.publish(
        rw_engine, jobs, tenant.tenant_id, "persona", persona.id, if_match=1, actor=actor, platform=PLATFORM
    )
    await configs.put_draft(
        rw_engine, tenant.tenant_id, "persona", persona.id, if_match=1, config=persona_json("Bela"), actor=actor
    )
    await configs.publish(
        rw_engine, jobs, tenant.tenant_id, "persona", persona.id, if_match=2, actor=actor, platform=PLATFORM
    )
    return persona


def audit_rows(pg, action: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(
            "select actor_kind, actor_id, resource_type, resource_id, before, after, ip from app.audit_log"
            " where action = %s order by created_at, id",
            (action,),
        ).fetchall()


async def test_app_rw_cannot_update_or_delete_audit_rows(rw_engine):
    rows = await insert_tenant(rw_engine, slug="acme")
    async with tenant_tx(rw_engine, rows.tenant_id) as conn:
        await write_audit(conn, rows.tenant_id, SYSTEM, "probe", "persona", None)
    for statement in ("update app.audit_log set action = 'x'", "delete from app.audit_log"):
        with pytest.raises(DBAPIError) as caught:
            async with tenant_tx(rw_engine, rows.tenant_id) as conn:
                await conn.execute(text(statement))
        assert isinstance(caught.value.orig, psycopg.errors.InsufficientPrivilege), statement
    async with tenant_tx(rw_engine, rows.tenant_id) as conn:
        assert (await conn.execute(text("select count(*) from app.audit_log"))).scalar_one() == 1


async def test_publish_by_api_key_audits_and_leaves_published_by_null(pg, rw_engine, jobs, tenant):
    key_id = new_id()
    persona = await published_twice(rw_engine, jobs, tenant, Actor("api_key", key_id))
    published = audit_rows(pg, "config.published")
    assert [row[:4] for row in published] == [("api_key", key_id, "persona", str(persona.id))] * 2
    after = published[1][5]
    assert after["version_no"] == 2
    assert set(after) == {"version_id", "version_no", "config_hash"}
    with psycopg.connect(pg.superuser_dsn) as conn:
        found = conn.execute(
            "select published_by from app.persona_versions where persona_id = %s", (persona.id,)
        ).fetchall()
    assert found == [(None,), (None,)]


async def test_publish_by_user_sets_published_by(pg, rw_engine, auth_engine, jobs, tenant):
    user_id = await insert_user(auth_engine, email="ed@x.test")
    persona = await configs.create(
        rw_engine,
        tenant.tenant_id,
        "persona",
        slug="asha",
        name="Asha",
        config=persona_json(),
        actor=Actor("user", user_id),
    )
    await configs.publish(
        rw_engine,
        jobs,
        tenant.tenant_id,
        "persona",
        persona.id,
        if_match=1,
        actor=Actor("user", user_id, ip="203.0.113.7"),
        platform=PLATFORM,
    )
    with psycopg.connect(pg.superuser_dsn) as conn:
        found = conn.execute(
            "select version_no, published_by from app.persona_versions where persona_id = %s", (persona.id,)
        ).fetchall()
    assert found == [(1, user_id)]
    [row] = audit_rows(pg, "config.published")
    assert (row[0], row[1], str(row[6])) == ("user", user_id, "203.0.113.7")


async def test_draft_save_audit_carries_before_and_after(pg, rw_engine, tenant):
    actor = Actor("api_key", new_id())
    persona = await configs.create(
        rw_engine, tenant.tenant_id, "persona", slug="asha", name="Asha", config=persona_json(), actor=actor
    )
    await configs.put_draft(
        rw_engine, tenant.tenant_id, "persona", persona.id, if_match=1, config=persona_json("Bela"), actor=actor
    )
    [row] = audit_rows(pg, "config.draft_saved")
    assert row[2:4] == ("persona", str(persona.id))
    assert row[4]["display_name"] == "Asha"
    assert row[5]["display_name"] == "Bela"


async def test_rollback_audit_carries_current_version_ids(pg, rw_engine, jobs, tenant):
    actor = Actor("api_key", new_id())
    persona = await published_twice(rw_engine, jobs, tenant, actor)
    with psycopg.connect(pg.superuser_dsn) as conn:
        first, second = (
            str(v)
            for (v,) in conn.execute(
                "select id from app.persona_versions where persona_id = %s order by version_no", (persona.id,)
            )
        )
    await configs.rollback(
        rw_engine, tenant.tenant_id, "persona", persona.id, version_id=UUID(first), platform=PLATFORM, actor=actor
    )
    [row] = audit_rows(pg, "config.rolled_back")
    assert (row[4], row[5]) == ({"current_version_id": second}, {"current_version_id": first})


async def test_rollback_audit_writes_json_null_when_nothing_was_current(pg, rw_engine, jobs, tenant):
    actor = Actor("api_key", new_id())
    persona = await published_twice(rw_engine, jobs, tenant, actor)
    with psycopg.connect(pg.superuser_dsn) as conn:
        found = conn.execute(
            "select id from app.persona_versions where persona_id = %s order by version_no limit 1", (persona.id,)
        ).fetchone()
        assert found is not None
        first: UUID = found[0]
        conn.execute("update app.personas set current_version_id = null where id = %s", (persona.id,))
        conn.commit()
    await configs.rollback(
        rw_engine, tenant.tenant_id, "persona", persona.id, version_id=first, platform=PLATFORM, actor=actor
    )
    [row] = audit_rows(pg, "config.rolled_back")
    assert (row[4], row[5]) == ({"current_version_id": None}, {"current_version_id": str(first)})


async def test_cli_api_key_create_is_audited_as_system(pg, cli_env, rw_engine):
    await insert_tenant(rw_engine, slug="acme")
    created = await asyncio.to_thread(
        runner.invoke, app, ["api-keys", "create", "--tenant", "acme", "--name", "ci", "--scopes", "read"]
    )
    assert created.exit_code == 0, created.output
    prefix = created.stdout.split("_")[2]
    revoked = await asyncio.to_thread(runner.invoke, app, ["api-keys", "revoke", "--prefix", prefix])
    assert revoked.exit_code == 0, revoked.output
    [made] = audit_rows(pg, "api_key.created")
    assert made[:3] == ("system", None, "api_key")
    assert made[5] == {"prefix": prefix, "name": "ci", "scopes": ["read"]}
    [gone] = audit_rows(pg, "api_key.revoked")
    assert gone[:3] == ("system", None, "api_key")
