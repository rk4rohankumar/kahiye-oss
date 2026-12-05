import asyncio
import hashlib
import re

from factories import insert_tenant
from sqlalchemy import select, text
from typer.testing import CliRunner, Result

from kahiye.cli import app
from kahiye.core.db import tenant_tx
from kahiye.core.models.tenancy import ApiKey
from kahiye.tenants.api_keys import SCOPES, create_api_key, has_active_key, parse_token

runner = CliRunner()
TOKEN = re.compile(r"kh_test_([0-9a-f]{12})_([A-Za-z0-9_-]{43})")


async def cli(*args: str) -> Result:
    return await asyncio.to_thread(runner.invoke, app, list(args))


async def keys(engine, tenant_id) -> list:
    async with tenant_tx(engine, tenant_id) as conn:
        return list((await conn.execute(select(ApiKey))).all())


async def test_create_api_key_prints_token_once_and_stores_sha256_of_the_secret(cli_env, rw_engine):
    rows = await insert_tenant(rw_engine, slug="acme")
    result = await cli("api-keys", "create", "--tenant", "acme", "--name", "ci", "--scopes", "calls:write, read")
    assert result.exit_code == 0, result.output
    [(prefix, secret)] = TOKEN.findall(result.stdout)
    assert result.stdout == f"kh_test_{prefix}_{secret}\n"
    [key] = await keys(rw_engine, rows.tenant_id)
    assert (key.prefix, key.name, key.scopes, key.created_by, key.revoked_at) == (
        prefix,
        "ci",
        ["calls:write", "read"],
        None,
        None,
    )
    assert key.secret_hash == hashlib.sha256(secret.encode()).digest()


async def test_create_api_key_rejects_unknown_scope_and_unknown_tenant(cli_env, rw_engine):
    rows = await insert_tenant(rw_engine, slug="acme")
    for args, message in (
        (["--tenant", "acme", "--scopes", "read,admin"], "unknown scopes: admin"),
        (["--tenant", "acme", "--scopes", ","], "at least one scope is required"),
        (["--tenant", "missing", "--scopes", "read"], "no tenant with slug missing"),
    ):
        result = await cli("api-keys", "create", "--name", "ci", *args)
        assert result.exit_code == 1, args
        assert message in result.stderr
    assert await keys(rw_engine, rows.tenant_id) == []


async def test_resolve_api_key_finds_the_created_key_with_tenant_unset(rw_engine):
    rows = await insert_tenant(rw_engine, slug="acme")
    key = await create_api_key(rw_engine, rows.tenant_id, name="seed", scopes=SCOPES, env="dev")
    parsed = parse_token(key.token)
    assert parsed is not None and parsed[0] == key.prefix
    async with rw_engine.connect() as conn:
        assert await conn.scalar(text("select current_setting('app.tenant_id', true)")) in (None, "")
        resolved = (
            await conn.execute(text("select * from platform.resolve_api_key(:prefix)"), {"prefix": key.prefix})
        ).one()
    assert (resolved.tenant_id, resolved.key_id, resolved.scopes, resolved.revoked_at) == (
        rows.tenant_id,
        key.key_id,
        list(SCOPES),
        None,
    )
    assert resolved.secret_hash == hashlib.sha256(parsed[1].encode()).digest()


async def test_revoke_is_idempotent(cli_env, rw_engine):
    rows = await insert_tenant(rw_engine, slug="acme")
    key = await create_api_key(rw_engine, rows.tenant_id, name="ci", scopes=["read"], env="test")
    assert await has_active_key(rw_engine, rows.tenant_id)
    first = await cli("api-keys", "revoke", "--prefix", key.prefix)
    assert (first.exit_code, first.stdout) == (0, f"revoked {key.prefix}\n")
    [revoked] = await keys(rw_engine, rows.tenant_id)
    assert revoked.revoked_at is not None
    second = await cli("api-keys", "revoke", "--prefix", key.prefix)
    assert second.exit_code == 0
    assert [k.revoked_at for k in await keys(rw_engine, rows.tenant_id)] == [revoked.revoked_at]
    assert not await has_active_key(rw_engine, rows.tenant_id)
    unknown = await cli("api-keys", "revoke", "--prefix", "000000000000")
    assert unknown.exit_code == 1
    assert "no API key with prefix 000000000000" in unknown.stderr
