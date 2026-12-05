import asyncio
import re

import psycopg
from typer.testing import CliRunner

from kahiye.auth.service import InvalidEmail
from kahiye.cli import app

runner = CliRunner()
LINK = re.compile(r"http://localhost:3000/invite/[A-Za-z0-9_-]{43}")


async def cli(*args: str):
    return await asyncio.to_thread(runner.invoke, app, list(args))


def admin_flag(pg, email: str) -> bool:
    with psycopg.connect(pg.superuser_dsn) as conn:
        row = conn.execute("select is_platform_admin from app.users where email = %s", (email,)).fetchone()
    assert row is not None
    return row[0]


async def test_platform_admin_grant_prints_link_once_and_is_idempotent(pg, cli_env, auth_engine):
    first = await cli("platform-admin", "grant", "--email", "Root@Example.test")
    assert first.exit_code == 0
    assert "platform admin: root@example.test" in first.stdout
    assert (first_link := LINK.search(first.stdout))
    assert admin_flag(pg, "root@example.test") is True

    second = await cli("platform-admin", "grant", "--email", "root@example.test")
    assert second.exit_code == 0
    assert "platform admin: root@example.test" in second.stdout
    assert (second_link := LINK.search(second.stdout))
    assert second_link.group() != first_link.group()

    with psycopg.connect(pg.superuser_dsn) as conn:
        conn.execute("update app.users set status = 'active' where email = 'root@example.test'")
        conn.commit()
    third = await cli("platform-admin", "grant", "--email", "root@example.test")
    assert third.exit_code == 0
    assert "platform admin: root@example.test" in third.stdout
    assert not LINK.search(third.stdout)


async def test_platform_admin_grant_rejects_an_invalid_email(cli_env):
    result = await cli("platform-admin", "grant", "--email", "not-an-email")
    assert result.exit_code == 2


async def test_platform_admin_grant_maps_the_services_invalid_email_to_exit_2(cli_env, monkeypatch):
    async def refuse(*args, **kwargs):
        raise InvalidEmail

    monkeypatch.setattr("kahiye.cli.grant_platform_admin", refuse)
    result = await cli("platform-admin", "grant", "--email", "root@example.test")
    assert result.exit_code == 2
    assert "not an email address" in result.stderr
