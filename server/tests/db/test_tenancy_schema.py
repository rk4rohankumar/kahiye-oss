from typing import LiteralString

import psycopg
import pytest
from factories import CONFIG_HASH, insert_tenant
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from kahiye.core.db import create_engine, tenant_tx
from kahiye.core.ids import new_id

TENANT = (
    "insert into app.tenants (id, slug, legal_name, sector, status, timezone, default_locale, default_agent_id)"
    " values (%(id)s, %(slug)s, 'Acme', %(sector)s, %(status)s, 'Asia/Kolkata', 'hi-IN', %(id)s)"
)
API_KEY = (
    "insert into app.api_keys (id, tenant_id, prefix, secret_hash, name, scopes)"
    " values (%(id)s, %(tenant_id)s, %(prefix)s, '\\x00', 'ci', %(scopes)s)"
)
SECRET = (
    "insert into app.secrets (id, tenant_id, name, purpose, ciphertext, kms_key_id)"
    " values (%(id)s, %(tenant_id)s, 'plivo', %(purpose)s, '\\x00', 'local')"
)
AUDIO = (
    "insert into app.audio_cache_entries (id, tenant_id, cache_key, kind, locale, persona_version_id, format,"
    " object_key, status) values (%(id)s, %(tenant_id)s, 'k', %(kind)s, 'hi-IN', %(persona_version_id)s,"
    " %(format)s, 'k.ulaw', %(audio_status)s)"
)
PERSONA_VERSION = (
    "insert into app.persona_versions (id, tenant_id, persona_id, version_no, config, config_hash)"
    " values (%(id)s, %(tenant_id)s, %(persona_id)s, 2, '{}', %(config_hash)s)"
)
GOOD = {
    "slug": "fresh",
    "sector": "other",
    "status": "active",
    "prefix": "kh_test_fresh",
    "scopes": ["read"],
    "purpose": "carrier",
    "kind": "greeting",
    "format": "ulaw8k",
    "audio_status": "ready",
    "config_hash": CONFIG_HASH,
}
CONSTRAINT_CASES = [
    pytest.param(TENANT, {"slug": "acme"}, psycopg.errors.UniqueViolation, id="duplicate slug"),
    pytest.param(TENANT, {"sector": "retail"}, psycopg.errors.CheckViolation, id="bad sector"),
    pytest.param(TENANT, {"status": "deleted"}, psycopg.errors.CheckViolation, id="bad status"),
    pytest.param(API_KEY, {"prefix": "kh_test_taken"}, psycopg.errors.UniqueViolation, id="duplicate prefix"),
    pytest.param(API_KEY, {"scopes": ["read", "admin"]}, psycopg.errors.CheckViolation, id="unknown scope"),
    pytest.param(API_KEY, {"scopes": []}, psycopg.errors.CheckViolation, id="empty scopes"),
    pytest.param(SECRET, {"purpose": "misc"}, psycopg.errors.CheckViolation, id="bad secret purpose"),
    pytest.param(AUDIO, {"kind": "jingle"}, psycopg.errors.CheckViolation, id="bad audio kind"),
    pytest.param(AUDIO, {"format": "mp3"}, psycopg.errors.CheckViolation, id="bad audio format"),
    pytest.param(AUDIO, {"audio_status": "stale"}, psycopg.errors.CheckViolation, id="bad audio status"),
    pytest.param(
        PERSONA_VERSION, {"config_hash": "sha256:XYZ"}, psycopg.errors.CheckViolation, id="malformed config hash"
    ),
]


async def test_tenant_without_default_agent_fails_at_commit(rw_engine):
    tenant_id, inserted = new_id(), False
    with pytest.raises(DBAPIError, match="tenants_id_default_agent_id_fkey") as caught:
        async with tenant_tx(rw_engine, tenant_id) as conn:
            await conn.execute(
                text(
                    "insert into app.tenants (id, slug, legal_name, sector, timezone, default_locale, default_agent_id)"
                    " values (:id, 'lonely', 'Lonely', 'other', 'Asia/Kolkata', 'hi-IN', :agent_id)"
                ),
                {"id": tenant_id, "agent_id": new_id()},
            )
            inserted = True
    assert inserted
    assert isinstance(caught.value.orig, psycopg.errors.ForeignKeyViolation)


async def test_tenant_with_starter_rows_commits_in_one_transaction(rw_engine):
    rows = await insert_tenant(rw_engine, slug="acme")
    async with tenant_tx(rw_engine, rows.tenant_id) as conn:
        linked = (
            await conn.execute(
                text(
                    "select t.default_agent_id, a.current_version_id, p.current_version_id"
                    " from app.tenants t, app.agents a, app.personas p"
                )
            )
        ).all()
    assert [tuple(row) for row in linked] == [(rows.agent_id, rows.agent_version_id, rows.persona_version_id)]


@pytest.mark.parametrize("column", ["config", "config_hash", "published_by"])
async def test_published_version_columns_are_immutable(rw_engine, column):
    rows = await insert_tenant(rw_engine, slug="acme")
    value = {"config": '{"schema_version": 2}', "config_hash": "sha256:" + "1" * 64, "published_by": new_id()}[column]
    for table in ("persona_versions", "agent_versions"):
        with pytest.raises(DBAPIError, match="published versions are immutable"):
            async with tenant_tx(rw_engine, rows.tenant_id) as conn:
                await conn.execute(text(f"update app.{table} set {column} = :value"), {"value": value})


@pytest.mark.parametrize(("sql", "overrides", "error"), CONSTRAINT_CASES)
async def test_tenancy_constraints(pg, rw_engine, sql: LiteralString, overrides, error):
    rows = await insert_tenant(rw_engine, slug="acme")
    params = GOOD | {"id": new_id(), "tenant_id": rows.tenant_id, "persona_id": rows.persona_id}
    params |= {"persona_version_id": rows.persona_version_id}
    with psycopg.connect(pg.superuser_dsn) as conn:
        conn.execute(API_KEY, params | {"id": new_id(), "prefix": "kh_test_taken"})
        conn.execute(sql, params)
        conn.rollback()
    with psycopg.connect(pg.superuser_dsn) as conn, pytest.raises(error):
        conn.execute(API_KEY, params | {"id": new_id(), "prefix": "kh_test_taken"})
        conn.execute(sql, params | overrides)


async def test_tenants_row_visible_only_to_its_own_tenant(pg, rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    await insert_tenant(rw_engine, slug="globex")
    engine = create_engine(pg.app_rw_dsn, pool_size=1, max_overflow=0)
    try:
        async with tenant_tx(engine, a.tenant_id) as conn:
            seen = (await conn.execute(text("select id from app.tenants"))).scalars().all()
        async with engine.begin() as conn:
            unset = (await conn.execute(text("select id from app.tenants"))).scalars().all()
    finally:
        await engine.dispose()
    assert seen == [a.tenant_id]
    assert unset == []


async def test_cross_tenant_insert_refused(rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    b = await insert_tenant(rw_engine, slug="globex")
    with pytest.raises(DBAPIError, match="row-level security") as caught:
        async with tenant_tx(rw_engine, a.tenant_id) as conn:
            await conn.execute(
                text(
                    "insert into app.api_keys (id, tenant_id, prefix, secret_hash, name, scopes)"
                    " values (:id, :tenant_id, 'kh_test_b', '\\x00', 'ci', array['read'])"
                ),
                {"id": new_id(), "tenant_id": b.tenant_id},
            )
    assert isinstance(caught.value.orig, psycopg.errors.InsufficientPrivilege)


async def test_composite_fk_blocks_cross_tenant_reference(rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    b = await insert_tenant(rw_engine, slug="globex")
    with pytest.raises(DBAPIError, match="agent_versions_tenant_id_agent_id_fkey") as caught:
        async with tenant_tx(rw_engine, a.tenant_id) as conn:
            await conn.execute(
                text(
                    "insert into app.agent_versions (id, tenant_id, agent_id, version_no, config, config_hash)"
                    " values (:id, :tenant_id, :agent_id, 2, '{}', :config_hash)"
                ),
                {"id": new_id(), "tenant_id": a.tenant_id, "agent_id": b.agent_id, "config_hash": CONFIG_HASH},
            )
    assert isinstance(caught.value.orig, psycopg.errors.ForeignKeyViolation)


async def test_list_tenants_filters_by_status_with_tenant_unset(rw_engine):
    tenants = {
        status: await insert_tenant(rw_engine, slug=status, status=status)
        for status in ("active", "suspended", "frozen")
    }
    async with rw_engine.begin() as conn:
        everyone = (await conn.execute(text("select * from platform.list_tenants()"))).scalars().all()
        active = (await conn.execute(text("select * from platform.list_tenants(array['active'])"))).scalars().all()
    assert everyone == sorted(rows.tenant_id for rows in tenants.values())
    assert active == [tenants["active"].tenant_id]


async def test_resolve_api_key_returns_row_with_tenant_unset_and_nothing_for_unknown_prefix(rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    key_id = new_id()
    async with tenant_tx(rw_engine, a.tenant_id) as conn:
        await conn.execute(
            text(
                "insert into app.api_keys (id, tenant_id, prefix, secret_hash, name, scopes)"
                " values (:id, :tenant_id, 'kh_test_abc', '\\x0102', 'ci', array['read', 'calls:write'])"
            ),
            {"id": key_id, "tenant_id": a.tenant_id},
        )
    async with rw_engine.begin() as conn:
        found = (await conn.execute(text("select * from platform.resolve_api_key('kh_test_abc')"))).all()
        unknown = (await conn.execute(text("select * from platform.resolve_api_key('kh_test_nope')"))).all()
    assert [tuple(row) for row in found] == [(a.tenant_id, key_id, b"\x01\x02", ["read", "calls:write"], None)]
    assert unknown == []
