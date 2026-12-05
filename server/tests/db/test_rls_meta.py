import psycopg
import pytest
from factories import insert_every_tenant_table, insert_tenant, insert_user
from psycopg import sql
from rls_checks import AUTH_ONLY, definer_violations, grant_violations, rls_violations, tenant_tables
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from kahiye.core.db import tenant_tx


def test_catalog_check_flags_a_tenant_table_without_forced_rls(pg):
    with psycopg.connect(pg.owner_dsn) as conn:
        conn.execute("create table app.meta_probe (id uuid, tenant_id uuid)")
        conn.execute("create table app.meta_orphan (id uuid)")
        flagged = [v for v in rls_violations(conn) if v.startswith("meta_")]
        conn.rollback()
    assert flagged == [
        "meta_orphan: no tenant_id and not on the platform allowlist",
        "meta_probe: row level security not enabled",
        "meta_probe: row level security not forced",
        "meta_probe: no tenant_isolation policy",
    ]


def test_catalog_check_flags_an_unexpected_or_widened_policy(pg):
    with psycopg.connect(pg.owner_dsn) as conn:
        conn.execute("create policy leak on app.calls for select to ops_ro using (true)")
        conn.execute("create policy platform_resolver_read on app.contacts to platform_resolver using (true)")
        conn.execute("alter policy platform_resolver_read on app.tenants to ops_ro")
        flagged = rls_violations(conn)
        conn.rollback()
    assert flagged == [
        "calls: unexpected policy leak",
        "contacts: unexpected policy platform_resolver_read",
        "tenants: platform_resolver_read policy is ('SELECT', ['ops_ro'], 'true', None)",
    ]


def test_catalog_has_no_rls_violations(pg):
    with psycopg.connect(pg.superuser_dsn) as conn:
        assert rls_violations(conn) == []


def test_definer_check_flags_public_executable_function(pg):
    with psycopg.connect(pg.owner_dsn) as conn:
        conn.execute("create function platform.meta_probe() returns int language sql as $$ select 1 $$")
        flagged = definer_violations(conn)
        conn.rollback()
    assert flagged[:4] == [
        "meta_probe(): owned by app_owner",
        "meta_probe(): not SECURITY DEFINER",
        "meta_probe(): search_path not pinned",
        "meta_probe(): EXECUTE granted to ['PUBLIC'], not ['app_rw']",
    ]
    assert flagged[4].startswith("platform functions differ: unexpected ['meta_probe()']")


def test_platform_functions_are_the_eleven_owned_by_platform_resolver_with_pinned_search_path_and_no_public_execute(pg):
    with psycopg.connect(pg.superuser_dsn) as conn:
        assert definer_violations(conn) == []


def test_grant_check_flags_an_unexpected_grant(pg):
    with psycopg.connect(pg.owner_dsn) as conn:
        conn.execute("grant select on app.secrets to app_auth")
        conn.execute("revoke insert on app.calls from app_rw")
        flagged = grant_violations(conn)
        conn.rollback()
    assert flagged == ["missing: calls app_rw INSERT", "unexpected: secrets app_auth SELECT"]


def test_grants_match_the_role_matrix(pg):
    with psycopg.connect(pg.superuser_dsn) as conn:
        assert grant_violations(conn) == []


async def test_app_rw_isolation_on_every_tenant_table(pg, rw_engine, auth_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    b = await insert_tenant(rw_engine, slug="globex")
    await insert_every_tenant_table(
        rw_engine,
        a.tenant_id,
        e164="+919000000001",
        user_id=await insert_user(auth_engine, email="a@x.test"),
    )
    await insert_every_tenant_table(
        rw_engine,
        b.tenant_id,
        e164="+919000000002",
        user_id=await insert_user(auth_engine, email="b@x.test"),
    )
    with psycopg.connect(pg.superuser_dsn) as conn:
        tables = tenant_tables(conn)
    for table in tables:
        key = "id" if table == "tenants" else "tenant_id"
        pk = "call_id" if table == "call_snapshots" else "id"
        overrides = f"'{key}', CAST(:b AS uuid)" + ("" if pk == key else f", '{pk}', gen_random_uuid()")
        params = {"b": b.tenant_id}
        async with tenant_tx(rw_engine, a.tenant_id) as conn:
            seen = await conn.execute(text(f"select count(*) from app.{table} where {key} = :b"), params)
            if table == "audit_log":
                updated = deleted = 0
            else:
                updated = (
                    await conn.execute(text(f"update app.{table} set {key} = {key} where {key} = :b"), params)
                ).rowcount
                deleted = (await conn.execute(text(f"delete from app.{table} where {key} = :b"), params)).rowcount
            assert (table, seen.scalar_one(), updated, deleted) == (table, 0, 0, 0)
        with pytest.raises(DBAPIError, match="row-level security") as caught:
            async with tenant_tx(rw_engine, a.tenant_id) as conn:
                await conn.execute(
                    text(
                        f"insert into app.{table} select (jsonb_populate_record(null::app.{table},"
                        f" to_jsonb(r) || jsonb_build_object({overrides}))).* from app.{table} r limit 1"
                    ),
                    params,
                )
        assert isinstance(caught.value.orig, psycopg.errors.InsufficientPrivilege), table
        async with tenant_tx(rw_engine, b.tenant_id) as conn:
            assert (await conn.execute(text(f"select count(*) from app.{table}"))).scalar_one() >= 1, table


def test_app_auth_cannot_read_any_non_auth_table(pg):
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        tables = [
            name
            for (name,) in conn.execute("select tablename from pg_tables where schemaname = 'app'")
            if name not in ("users", *AUTH_ONLY)
        ]
        conn.execute("set role app_auth")
        for table in tables:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql.SQL("select 1 from app.{} limit 1").format(sql.Identifier(table)))
    assert len(tables) == 29


async def test_ops_ro_reads_only_through_rls(pg, rw_engine, auth_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    b = await insert_tenant(rw_engine, slug="globex")
    await insert_every_tenant_table(
        rw_engine,
        a.tenant_id,
        e164="+919000000001",
        user_id=await insert_user(auth_engine, email="a@x.test"),
    )
    await insert_every_tenant_table(
        rw_engine,
        b.tenant_id,
        e164="+919000000002",
        user_id=await insert_user(auth_engine, email="b@x.test"),
    )
    with psycopg.connect(pg.superuser_dsn) as conn:
        conn.execute("set role ops_ro")
        assert conn.execute("select count(*) from app.calls").fetchall() == [(0,)]
        conn.execute("select set_config('app.tenant_id', %s, true)", (str(a.tenant_id),))
        assert conn.execute("select tenant_id from app.calls").fetchall() == [(a.tenant_id,)]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "insert into app.dnc_entries (id, tenant_id, phone_hmac, source)"
                " values (gen_random_uuid(), %s, '\\x01', 'manual')",
                (a.tenant_id,),
            )
