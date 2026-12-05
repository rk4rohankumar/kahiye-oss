import asyncio
import json

import click
import psycopg
import pytest
from sqlalchemy import update
from typer.testing import CliRunner, Result

from kahiye.cli import app
from kahiye.core.models.platform import PlatformSettingsRow
from kahiye.core.platform_settings import allowlist_add, is_allowlisted, load_platform_settings

runner = CliRunner()
SEEDED = {
    "a2p_enforce_from": "2026-11-17",
    "retention_floor_from": "2027-05-13",
    "retention_floor_days": 365,
    "platform_dnc_enabled": True,
    "media_endpoint_allowlist": [],
    "engine_default_cap": 6,
    "carrier_limits": {"default": {"max_concurrent": 50, "cps": 2, "inbound_headroom": 10}},
    "sonnet5_live_thinking": "disabled",
    "default_turn_profile": {"name": "pstn_v1", "version": 1},
    "rate_card": {},
    "updated_by": None,
}


async def cli(*args: str) -> Result:
    return await asyncio.to_thread(runner.invoke, app, list(args))


async def stored(engine) -> dict:
    async with engine.connect() as conn:
        return (await load_platform_settings(conn)).model_dump(mode="json")


async def test_show_prints_the_seeded_settings(cli_env):
    result = await cli("platform-settings", "show")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == SEEDED


@pytest.mark.parametrize(
    "key, value, message",
    [
        (
            "media_endpoint_allowlist",
            '[{"host": "voice.example.test", "adr": "0001"}]',
            "kahiye platform-settings allowlist add|remove",
        ),
        ("updated_by", '"someone"', "updated_by is not settable"),
        ("colour", '"blue"', "colour is not settable"),
    ],
)
async def test_set_refuses_media_endpoint_allowlist_updated_by_and_unknown_keys(
    cli_env, rw_engine, key, value, message
):
    result = await cli("platform-settings", "set", key, value)
    assert result.exit_code == 1
    assert message in result.stderr
    assert await stored(rw_engine) == SEEDED


async def test_set_validates_and_audits_updated_by(cli_env, rw_engine):
    for value, message in (
        ('"x"', "engine_default_cap: Input should be a valid integer"),
        ("0", "engine_default_cap: Input should be greater than or equal to 1"),
        ("{8", "engine_default_cap: invalid JSON"),
    ):
        result = await cli("platform-settings", "set", "engine_default_cap", value)
        assert result.exit_code == 1, value
        assert message in result.stderr
    carrier = await cli("platform-settings", "set", "carrier_limits", '{"default": {"max_concurrent": 60, "cps": 2}}')
    assert carrier.exit_code == 1
    assert "carrier_limits.default.inbound_headroom: Field required" in carrier.stderr
    assert await stored(rw_engine) == SEEDED

    result = await cli("platform-settings", "set", "engine_default_cap", "8")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) | {"engine_default_cap": 6, "updated_by": None} == SEEDED
    result = await cli("platform-settings", "set", "a2p_enforce_from", '"2026-12-01"')
    assert result.exit_code == 0, result.output
    assert await stored(rw_engine) == SEEDED | {
        "engine_default_cap": 8,
        "a2p_enforce_from": "2026-12-01",
        "updated_by": "cli",
    }


async def test_set_default_turn_profile_requires_an_active_profile(cli_env, pg, rw_engine):
    missing = await cli("platform-settings", "set", "default_turn_profile", '{"name": "pstn_z", "version": 1}')
    assert missing.exit_code == 1
    assert "default_turn_profile: pstn_z v1 is not an active turn profile" in missing.stderr
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute("update app.turn_profiles set status = 'retired' where name = 'pstn_a'")
        try:
            retired = await cli("platform-settings", "set", "default_turn_profile", '{"name": "pstn_a", "version": 1}')
        finally:
            conn.execute("update app.turn_profiles set status = 'active' where name = 'pstn_a'")
    assert retired.exit_code == 1
    assert "pstn_a v1 is not an active turn profile" in retired.stderr
    assert await stored(rw_engine) == SEEDED

    result = await cli("platform-settings", "set", "default_turn_profile", '{"name": "pstn_b", "version": 1}')
    assert result.exit_code == 0, result.output
    assert (await stored(rw_engine))["default_turn_profile"] == {"name": "pstn_b", "version": 1}


async def test_allowlist_add_requires_an_adr_and_stores_host_with_adr(cli_env, rw_engine):
    missing = await cli("platform-settings", "allowlist", "add", "voice.example.test")
    assert missing.exit_code == 2
    assert "Missing option '--adr'" in click.unstyle(missing.stderr)
    for host, adr, message in (
        ("voice.example.test", "1", "adr: String should match pattern"),
        ("https://voice.example.test", "0001", "host: String should match pattern"),
        ("localhost", "0001", "host: String should match pattern"),
    ):
        result = await cli("platform-settings", "allowlist", "add", host, "--adr", adr)
        assert result.exit_code == 1, host
        assert message in result.stderr
    assert await stored(rw_engine) == SEEDED

    for _ in range(2):
        result = await cli("platform-settings", "allowlist", "add", "Voice.Example.Test", "--adr", "0001")
        assert result.exit_code == 0, result.output
        assert result.stdout == "allowlisted voice.example.test (ADR 0001)\n"
    settings = await stored(rw_engine)
    assert settings["media_endpoint_allowlist"] == [{"host": "voice.example.test", "adr": "0001"}]
    assert settings["updated_by"] == "cli"
    async with rw_engine.connect() as conn:
        loaded = await load_platform_settings(conn)
    assert is_allowlisted(loaded, "VOICE.Example.Test") and not is_allowlisted(loaded, "media.example.test")
    result = await cli("platform-settings", "allowlist", "add", "voice.example.test", "--adr", "0002")
    assert result.exit_code == 0, result.output
    assert (await stored(rw_engine))["media_endpoint_allowlist"] == [{"host": "voice.example.test", "adr": "0002"}]


async def test_allowlist_remove_is_idempotent(cli_env, rw_engine):
    for host in ("voice.example.test", "media.example.test"):
        assert (await cli("platform-settings", "allowlist", "add", host, "--adr", "0001")).exit_code == 0
    for _ in range(2):
        result = await cli("platform-settings", "allowlist", "remove", "voice.example.test")
        assert result.exit_code == 0, result.output
        assert result.stdout == "removed voice.example.test\n"
    assert (await stored(rw_engine))["media_endpoint_allowlist"] == [{"host": "media.example.test", "adr": "0001"}]


async def test_concurrent_allowlist_adds_keep_both_entries(rw_engine):
    async with rw_engine.begin() as first:
        await load_platform_settings(first, for_update=True)
        second = asyncio.create_task(allowlist_add(rw_engine, "media.example.test", "0002", updated_by="second"))
        await asyncio.sleep(0.5)
        assert not second.done()
        voice = [{"host": "voice.example.test", "adr": "0001"}]
        await first.execute(update(PlatformSettingsRow).values(media_endpoint_allowlist=voice, updated_by="first"))
    await second
    assert (await stored(rw_engine))["media_endpoint_allowlist"] == [
        {"host": "voice.example.test", "adr": "0001"},
        {"host": "media.example.test", "adr": "0002"},
    ]
