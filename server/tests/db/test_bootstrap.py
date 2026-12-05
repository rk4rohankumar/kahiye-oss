from typing import LiteralString

import psycopg
from pydantic import SecretStr
from sqlalchemy import text
from testcontainers.community.postgres import PostgresContainer
from typer.testing import CliRunner

from kahiye.cli import app
from kahiye.core.bootstrap import bootstrap_db
from kahiye.core.db import create_engine, tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.settings import Settings

runner = CliRunner()
ROLES = {
    "app_owner": (True, False, False),
    "app_rw": (True, False, False),
    "app_auth": (True, False, False),
    "ops_ro": (True, False, False),
    "platform_resolver": (False, False, False),
    "app_migrator": (False, False, True),
}
SCHEMA_PRIVILEGES = [
    ("app_rw", "app", "USAGE", True),
    ("app_auth", "app", "USAGE", True),
    ("ops_ro", "app", "USAGE", True),
    ("platform_resolver", "app", "USAGE", True),
    ("app_rw", "platform", "USAGE", True),
    ("platform_resolver", "platform", "CREATE", True),
    ("app_owner", "public", "CREATE", True),
    ("app_rw", "app", "CREATE", False),
    ("app_rw", "platform", "CREATE", False),
    ("app_rw", "public", "CREATE", False),
]


def query(dsn: str, sql: LiteralString, *params: object) -> list[tuple]:
    with psycopg.connect(dsn) as conn:
        return conn.execute(sql, params).fetchall()


def can_log_in(dsn: str) -> bool:
    try:
        psycopg.connect(dsn).close()
    except psycopg.OperationalError:
        return False
    return True


def test_bootstrap_creates_roles_with_spec_attributes(pg):
    rows = query(
        pg.superuser_dsn,
        "select rolname, rolcanlogin, rolsuper, rolbypassrls from pg_roles where rolname = any(%s)",
        list(ROLES),
    )
    assert {name: flags for name, *flags in rows} == {name: list(flags) for name, flags in ROLES.items()}


def test_bootstrap_creates_database_and_schemas_owned_by_app_owner(pg):
    owners = query(
        pg.superuser_dsn,
        "select nspname, nspowner::regrole::text from pg_namespace where nspname in ('app', 'platform')",
    )
    assert dict(owners) == {"app": "app_owner", "platform": "app_owner"}
    granted = [
        (
            role,
            schema,
            privilege,
            query(pg.superuser_dsn, "select has_schema_privilege(%s, %s, %s)", role, schema, privilege)[0][0],
        )
        for role, schema, privilege, _ in SCHEMA_PRIVILEGES
    ]
    assert granted == SCHEMA_PRIVILEGES


def test_app_owner_membership_in_platform_resolver_does_not_inherit(pg):
    rows = query(
        pg.superuser_dsn,
        "select inherit_option, set_option from pg_auth_members"
        " where roleid = 'platform_resolver'::regrole and member = 'app_owner'::regrole",
    )
    assert rows == [(False, True)]


def test_app_rw_has_statement_and_idle_timeouts(pg):
    rows = query(
        pg.superuser_dsn,
        "select setconfig from pg_db_role_setting where setrole = 'app_rw'::regrole and setdatabase = 0",
    )
    assert rows == [(["statement_timeout=5s", "idle_in_transaction_session_timeout=30s"],)]


def test_bootstrap_is_idempotent_and_resets_passwords(pg):
    rotated_dsn = pg.app_rw_dsn.replace(":app_rw_test@", ":app_rw_rotated@")
    rotated = pg.settings.model_copy(update={"database_url": SecretStr(rotated_dsn)})
    try:
        report = bootstrap_db(rotated)
        assert "app_rw: updated" in report
        assert "database kahiye: exists" in report
        assert can_log_in(rotated_dsn)
        assert not can_log_in(pg.app_rw_dsn)
    finally:
        bootstrap_db(pg.settings)
    assert can_log_in(pg.app_rw_dsn)


def test_ops_ro_cannot_log_in_without_password_and_can_with_stdin(pg, cli_env):
    ops_ro_dsn = pg.app_rw_dsn.replace("app_rw:app_rw_test@", "ops_ro:s3cret@")
    assert not can_log_in(ops_ro_dsn)
    result = runner.invoke(app, ["bootstrap-db", "--ops-ro-password-stdin"], input="s3cret\n")
    assert result.exit_code == 0, result.output
    assert can_log_in(ops_ro_dsn)
    empty = runner.invoke(app, ["bootstrap-db", "--ops-ro-password-stdin"], input="\n")
    assert empty.exit_code == 1
    assert "empty" in empty.stderr
    assert runner.invoke(app, ["bootstrap-db"]).exit_code == 0
    assert not can_log_in(ops_ro_dsn)


def test_bootstrap_refuses_dsn_for_wrong_role(pg, cli_env, monkeypatch):
    monkeypatch.setenv("KAHIYE_DATABASE_URL", pg.owner_dsn)
    result = runner.invoke(app, ["bootstrap-db"])
    assert result.exit_code == 1
    assert result.stderr == "KAHIYE_DATABASE_URL must connect as app_rw\n"


def test_bootstrap_reports_bypassrls(pg):
    assert "app_migrator: BYPASSRLS accepted" in bootstrap_db(pg.settings)


def test_bootstrap_as_a_createrole_master_omits_app_migrator():
    image = PostgresContainer(
        "postgres:17-alpine", username="postgres", password="postgres", dbname="postgres", driver=None
    )
    with image as container:
        address = f"{container.get_container_host_ip()}:{container.get_exposed_port(5432)}"
        superuser = f"postgresql://postgres:postgres@{address}/kahiye"
        with psycopg.connect(f"postgresql://postgres:postgres@{address}/postgres", autocommit=True) as conn:
            conn.execute("create role master login createrole createdb password 'master'")
        settings = Settings.model_validate(
            {
                "env": "test",
                "database_url": f"postgresql://app_rw:app_rw_test@{address}/kahiye",
                "auth_database_url": f"postgresql://app_auth:app_auth_test@{address}/kahiye",
                "migrate_database_url": f"postgresql://app_owner:app_owner_test@{address}/kahiye",
                "bootstrap_database_url": f"postgresql://master:master@{address}/postgres",
            }
        )
        assert bootstrap_db(settings)[5:] == [
            "app_migrator: BYPASSRLS refused, role omitted",
            "database kahiye: created",
            "schemas app, platform: ready",
        ]
        assert "database kahiye: exists" in bootstrap_db(settings)
        roles = query(superuser, "select rolname from pg_roles where rolname = any(%s) order by 1", list(ROLES))
        assert [name for (name,) in roles] == sorted(set(ROLES) - {"app_migrator"})
        master_membership = query(
            superuser,
            "select bool_or(inherit_option), bool_or(set_option) from pg_auth_members"
            " where roleid = 'app_owner'::regrole and member = 'master'::regrole",
        )
        assert master_membership == [(False, True)]
        granted = [
            (
                role,
                schema,
                privilege,
                query(superuser, "select has_schema_privilege(%s, %s, %s)", role, schema, privilege)[0][0],
            )
            for role, schema, privilege, _ in SCHEMA_PRIVILEGES
        ]
        assert granted == SCHEMA_PRIVILEGES


def test_bootstrap_sends_scram_verifiers_never_cleartext_passwords():
    image = PostgresContainer(
        "postgres:17-alpine", username="postgres", password="postgres", dbname="postgres", driver=None
    ).with_command("postgres -c log_statement=ddl")
    with image as container:
        address = f"{container.get_container_host_ip()}:{container.get_exposed_port(5432)}"
        settings = Settings.model_validate(
            {
                "env": "test",
                "database_url": f"postgresql://app_rw:app_rw_test@{address}/kahiye",
                "auth_database_url": f"postgresql://app_auth:app_auth_test@{address}/kahiye",
                "migrate_database_url": f"postgresql://app_owner:app_owner_test@{address}/kahiye",
                "bootstrap_database_url": f"postgresql://postgres:postgres@{address}/postgres",
            }
        )
        bootstrap_db(settings, ops_ro_password="ops_ro_test")
        log = b"".join(container.get_logs())
    assert b"SCRAM-SHA-256$" in log
    for password in (b"app_rw_test", b"app_auth_test", b"app_owner_test", b"ops_ro_test"):
        assert password not in log


async def test_tenant_tx_scopes_setting_to_transaction(pg):
    engine = create_engine(pg.app_rw_dsn, pool_size=1, max_overflow=0)
    tenant_id = new_id()
    try:
        async with tenant_tx(engine, tenant_id) as conn:
            pid, setting = (
                await conn.execute(text("select pg_backend_pid(), current_setting('app.tenant_id', true)"))
            ).one()
            assert setting == str(tenant_id)
        async with engine.connect() as conn:
            after = (
                await conn.execute(
                    text(
                        "select pg_backend_pid(), current_setting('app.tenant_id', true),"
                        " nullif(current_setting('app.tenant_id', true), '')"
                    )
                )
            ).one()
        assert tuple(after) == (pid, "", None)
    finally:
        await engine.dispose()
