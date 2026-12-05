import psycopg
import pytest
from factories import CONFIG_HASH, insert_membership, insert_tenant, insert_user
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id

AUTH_ONLY = ("user_credentials", "user_sessions", "auth_tokens", "auth_throttle")
INSERT_USER = "insert into app.users (id, email) values (gen_random_uuid(), %s)"


def test_users_email_must_be_lower_and_trimmed(pg):
    with psycopg.connect(pg.superuser_dsn) as conn:
        for email in ("A@x.test", " a@x.test"):
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute(INSERT_USER, (email,))
            conn.rollback()
        conn.execute(INSERT_USER, ("a@x.test",))


def test_app_rw_reads_only_public_user_columns(pg):
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute(INSERT_USER, ("a@x.test",))
        conn.execute("set role app_rw")
        rows = conn.execute("select id, email, display_name, status, is_platform_admin from app.users").fetchall()
        assert [(r[1], r[3], r[4]) for r in rows] == [("a@x.test", "invited", False)]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("select last_login_at from app.users")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("select * from app.users")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(INSERT_USER, ("b@x.test",))


@pytest.mark.parametrize("table", AUTH_ONLY)
def test_app_rw_has_no_access_to_auth_only_tables(pg, table):
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute("set role app_rw")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql.SQL("select 1 from app.{}").format(sql.Identifier(table)))


def test_app_auth_writes_auth_tables_but_not_memberships(pg):
    with psycopg.connect(pg.app_auth_dsn) as conn:
        [(user_id,)] = conn.execute(
            "insert into app.users (id, email) values (gen_random_uuid(), 'a@x.test') returning id"
        ).fetchall()
        conn.execute("update app.users set last_login_at = now() where id = %s", (user_id,))
        conn.execute("insert into app.user_credentials (user_id, password_hash) values (%s, 'h')", (user_id,))
        conn.execute("update app.user_credentials set failed_login_count = 1 where user_id = %s", (user_id,))
        conn.execute(
            "insert into app.user_sessions (id, token_hash, user_id, idle_expires_at, absolute_expires_at, ip)"
            " values (gen_random_uuid(), '\\x01', %s, now(), now(), '127.0.0.1')",
            (user_id,),
        )
        conn.execute(
            "insert into app.auth_tokens (id, user_id, kind, token_hash, expires_at)"
            " values (gen_random_uuid(), %s, 'invite', '\\x02', now())",
            (user_id,),
        )
        conn.execute("insert into app.auth_throttle (bucket_key, window_started_at, attempts) values ('k', now(), 1)")
        for table in AUTH_ONLY:
            conn.execute(sql.SQL("delete from app.{}").format(sql.Identifier(table)))
        conn.commit()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("delete from app.users")
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("select 1 from app.memberships")


async def test_user_memberships_returns_slug_role_and_tenant_status_with_tenant_unset(rw_engine, auth_engine):
    zeta = await insert_tenant(rw_engine, slug="zeta", status="frozen")
    acme = await insert_tenant(rw_engine, slug="acme")
    other = await insert_tenant(rw_engine, slug="other")
    user = await insert_user(auth_engine, email="a@x.test")
    stranger = await insert_user(auth_engine, email="b@x.test")
    await insert_membership(rw_engine, zeta.tenant_id, user, "viewer")
    await insert_membership(rw_engine, acme.tenant_id, user, "owner")
    await insert_membership(rw_engine, other.tenant_id, stranger, "admin")
    async with rw_engine.begin() as conn:
        rows = (await conn.execute(text("select * from platform.user_memberships(:u)"), {"u": user})).all()
    assert [tuple(r) for r in rows] == [
        (acme.tenant_id, "acme", "owner", "active"),
        (zeta.tenant_id, "zeta", "viewer", "frozen"),
    ]


async def test_membership_role_is_checked(rw_engine, auth_engine):
    rows = await insert_tenant(rw_engine, slug="acme")
    user = await insert_user(auth_engine, email="a@x.test")
    with pytest.raises(IntegrityError, match="memberships_role_check"):
        await insert_membership(rw_engine, rows.tenant_id, user, "root")


@pytest.mark.parametrize("table", ["persona_versions", "agent_versions"])
async def test_version_authors_reference_users(rw_engine, auth_engine, table):
    rows = await insert_tenant(rw_engine, slug="acme")
    parent = "persona_id" if table == "persona_versions" else "agent_id"
    insert = text(
        f"insert into app.{table} (id, tenant_id, {parent}, version_no, config, config_hash, published_by)"
        " values (:id, :t, :p, 2, '{}', :h, :by)"
    )
    params = {"t": rows.tenant_id, "p": rows.persona_id if parent == "persona_id" else rows.agent_id, "h": CONFIG_HASH}
    with pytest.raises(IntegrityError, match=f"{table}_published_by_fkey"):
        async with tenant_tx(rw_engine, rows.tenant_id) as conn:
            await conn.execute(insert, params | {"id": new_id(), "by": new_id()})
    user = await insert_user(auth_engine, email="a@x.test")
    async with tenant_tx(rw_engine, rows.tenant_id) as conn:
        await conn.execute(insert, params | {"id": new_id(), "by": user})


async def test_api_key_author_references_users(rw_engine):
    rows = await insert_tenant(rw_engine, slug="acme")
    with pytest.raises(IntegrityError, match="api_keys_created_by_fkey"):
        async with tenant_tx(rw_engine, rows.tenant_id) as conn:
            await conn.execute(
                text(
                    "insert into app.api_keys (id, tenant_id, prefix, secret_hash, name, scopes, created_by)"
                    " values (gen_random_uuid(), :t, 'kh_test_x', '\\x00', 'ci', '{read}', gen_random_uuid())"
                ),
                {"t": rows.tenant_id},
            )
