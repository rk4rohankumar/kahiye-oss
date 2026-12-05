import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from engine_harness import SeededTenant, seed_inbound_tenant
from test_prepare_call import PSTN_C
from typer.testing import CliRunner, Result

from kahiye.callsetup import prepare_call
from kahiye.cli import app
from kahiye.contracts import CallSetupInputs, Faults
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms

runner = CliRunner()
KMS = LocalKms(bytes(range(32)))
NUMBER = "+919000000001"
REFUSED = "faults are not allowed for this number's tenant (KAHIYE_ENV=prod, tenant not internal)\n"


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    return await seed_inbound_tenant(rw_engine, KMS)


async def cli(*args: str) -> Result:
    return await asyncio.to_thread(runner.invoke, app, list(args))


def columns(pg) -> tuple[Any, Any]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        found = conn.execute("select test_faults, test_turn_profile from app.phone_numbers").fetchone()
    assert found is not None
    return found


async def test_faults_set_writes_the_validated_column(pg, cli_env, tenant):
    for _ in range(2):
        result = await cli("faults", "set", "--number", NUMBER, '{"stt_fail_after_s": 20}')
        assert (result.exit_code, result.stdout) == (0, f"test_faults set for {NUMBER}\n")
    assert columns(pg) == (Faults(stt_fail_after_s=20).model_dump(mode="json"), None)


async def test_faults_set_clear_nulls_it(pg, cli_env, tenant):
    await cli("faults", "set", "--number", NUMBER, '{"llm_ttft_delay_s": 5}')
    for _ in range(2):
        result = await cli("faults", "set", "--number", NUMBER, "--clear")
        assert (result.exit_code, result.stdout) == (0, f"test_faults cleared for {NUMBER}\n")
    with psycopg.connect(pg.superuser_dsn) as conn:
        assert conn.execute("select test_faults is null from app.phone_numbers").fetchone() == (True,)


@pytest.mark.parametrize("command", ["faults", "turn-profile"])
async def test_faults_set_refuses_in_prod_for_an_external_tenant(pg, cli_env, tenant, monkeypatch, command):
    monkeypatch.setenv("KAHIYE_ENV", "prod")
    payload = '{"stt_fail_after_s": 20}' if command == "faults" else json.dumps(PSTN_C)
    result = await cli(command, "set", "--number", NUMBER, payload)
    assert (result.exit_code, result.stderr) == (1, REFUSED)
    cleared = await cli(command, "set", "--number", NUMBER, "--clear")
    assert (cleared.exit_code, cleared.stderr) == (1, REFUSED)
    assert columns(pg) == (None, None)


async def test_faults_set_allows_an_internal_tenant_in_prod(pg, cli_env, tenant, monkeypatch):
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute("update app.tenants set internal = true")
    monkeypatch.setenv("KAHIYE_ENV", "prod")
    result = await cli("faults", "set", "--number", NUMBER, '{"stt_fail_after_s": 20}')
    assert (result.exit_code, columns(pg)[0]["stt_fail_after_s"]) == (0, 20)


async def test_turn_profile_set_validates_against_turn_profile(pg, cli_env, tenant):
    bad = PSTN_C | {"vad": PSTN_C["vad"] | {"start_secs": 0}}
    result = await cli("turn-profile", "set", "--number", NUMBER, json.dumps(bad))
    assert (result.exit_code, result.stderr) == (1, "vad.start_secs: Input should be greater than 0\n")
    faults = await cli("faults", "set", "--number", NUMBER, '{"lookup_hang": false}')
    assert (faults.exit_code, faults.stderr) == (1, "test_faults: Value error, faults must inject at least one fault\n")
    not_json = await cli("faults", "set", "--number", NUMBER, "{stt")
    assert (not_json.exit_code, not_json.stderr) == (
        1,
        "test_faults: Invalid JSON: key must be a string at line 1 column 2\n",
    )
    assert columns(pg) == (None, None)


async def test_turn_profile_set_then_inbound_prepare_compiles_the_override(pg, cli_env, rw_engine, tenant):
    override = PSTN_C | {"silence": PSTN_C["silence"] | {"idle_timeout_s": 2}}
    result = await cli("turn-profile", "set", "--number", NUMBER, json.dumps(override))
    assert (result.exit_code, result.stdout) == (0, f"test_turn_profile set for {NUMBER}\n")
    inputs = CallSetupInputs(
        tenant_id=tenant.tenant_id,
        direction="inbound",
        phone_number_id=tenant.phone_number_id,
        from_e164="+919000000002",
        to_e164=NUMBER,
        call_id=new_id(),
        now=datetime(2026, 10, 6, 10, 0, tzinfo=UTC),
        lookup_budget_ms=1500,
        retries=0,
    )
    profile = (await prepare_call(rw_engine, inputs, env="test", dry_run=True)).compiled.turn_profile
    assert (profile.name, profile.config.silence.idle_timeout_s) == ("pstn_c+override", 2)


async def test_unknown_number_fails(pg, cli_env, tenant):
    for command, payload in (("faults", '{"stt_fail_after_s": 20}'), ("turn-profile", "--clear")):
        result = await cli(command, "set", "--number", "+919000000009", payload)
        assert (result.exit_code, result.stderr) == (1, "number not found: +919000000009\n")


@pytest.mark.parametrize("args", [['{"stt_fail_after_s": 20}', "--clear"], []], ids=["both", "neither"])
async def test_payload_and_clear_together_is_a_usage_error(pg, cli_env, tenant, args):
    result = await cli("faults", "set", "--number", NUMBER, *args)
    assert (result.exit_code, result.stderr) == (2, "give either a JSON payload or --clear\n")
    assert columns(pg) == (None, None)
