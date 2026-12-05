from typing import LiteralString

import psycopg
from psycopg import sql
from psycopg.abc import ConnParam
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from kahiye.core.db import required_dsn
from kahiye.core.settings import Settings

DATABASE = "kahiye"
PLAIN = "NOSUPERUSER NOBYPASSRLS"
DSN_ROLES = (("migrate_database_url", "app_owner"), ("database_url", "app_rw"), ("auth_database_url", "app_auth"))
ROLE_SETTINGS = """
ALTER ROLE app_rw SET statement_timeout = '5s';
ALTER ROLE app_rw SET idle_in_transaction_session_timeout = '30s';
GRANT platform_resolver TO app_owner WITH INHERIT FALSE, SET TRUE;
GRANT app_owner TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;
"""
SCHEMAS = """
CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION app_owner;
CREATE SCHEMA IF NOT EXISTS platform AUTHORIZATION app_owner;
GRANT USAGE, CREATE ON SCHEMA public TO app_owner;
SET ROLE app_owner;
GRANT USAGE ON SCHEMA app TO app_rw, app_auth, ops_ro, platform_resolver;
GRANT USAGE ON SCHEMA platform TO app_rw;
GRANT USAGE, CREATE ON SCHEMA platform TO platform_resolver;
RESET ROLE;
"""


class BootstrapRefused(Exception):
    pass


def _password(conn: psycopg.Connection, role: str, plain: ConnParam) -> sql.Literal:
    if plain is None:
        return sql.Literal(None)
    return sql.Literal(conn.pgconn.encrypt_password(str(plain).encode(), role.encode(), b"scram-sha-256").decode())


def _upsert_role(
    conn: psycopg.Connection, role: str, login: bool, flags: LiteralString, password: sql.Composable | None = None
) -> str:
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
    attrs: LiteralString = "LOGIN" if login else "NOLOGIN"
    if not exists or conn.info.parameter_status("is_superuser") == "on":
        attrs = f"{attrs} {flags}"
    stmt = sql.SQL("{} ROLE {} {}").format(
        sql.SQL("ALTER" if exists else "CREATE"), sql.Identifier(role), sql.SQL(attrs)
    )
    if password is not None:
        stmt += sql.SQL(" PASSWORD {}").format(password)
    conn.execute(stmt)
    return f"{role}: {'updated' if exists else 'created'}"


def bootstrap_db(settings: Settings, *, ops_ro_password: str | None = None) -> list[str]:
    settings.require("bootstrap_database_url", *(field for field, _ in DSN_ROLES))
    params = {role: conninfo_to_dict(required_dsn(settings, field)) for field, role in DSN_ROLES}
    for field, role in DSN_ROLES:
        if params[role].get("user") != role:
            raise BootstrapRefused(f"KAHIYE_{field.upper()} must connect as {role}")
    bootstrap = required_dsn(settings, "bootstrap_database_url")
    report = []
    with psycopg.connect(bootstrap, autocommit=True) as conn:
        for role, role_params in params.items():
            report.append(_upsert_role(conn, role, True, PLAIN, _password(conn, role, role_params.get("password"))))
        report.append(_upsert_role(conn, "ops_ro", True, PLAIN, _password(conn, "ops_ro", ops_ro_password)))
        report.append(_upsert_role(conn, "platform_resolver", False, PLAIN))
        try:
            _upsert_role(conn, "app_migrator", False, "NOSUPERUSER BYPASSRLS")
            report.append("app_migrator: BYPASSRLS accepted")
        except psycopg.errors.InsufficientPrivilege:
            report.append("app_migrator: BYPASSRLS refused, role omitted")
        conn.execute(ROLE_SETTINGS)
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DATABASE,)).fetchone():
            report.append(f"database {DATABASE}: exists")
        else:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DATABASE)))
            report.append(f"database {DATABASE}: created")
    with psycopg.connect(make_conninfo(bootstrap, dbname=DATABASE), autocommit=True) as conn:
        conn.execute(SCHEMAS)
    report.append("schemas app, platform: ready")
    return report
