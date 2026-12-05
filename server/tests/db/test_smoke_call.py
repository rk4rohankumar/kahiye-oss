import asyncio
import time
from typing import Any

import psycopg
import pytest
from engine_harness import CALLEE, SeededTenant, seed_outbound_tenant
from factories import insert_phone_number
from typer.testing import CliRunner, Result

from kahiye.cli import app
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms

runner = CliRunner()
KMS = LocalKms(bytes(range(32)))
CLOSED = {"KAHIYE_ENV": "test", "KAHIYE_DATABASE_URL": "postgresql://app_rw:unused@127.0.0.1:9/kahiye"}


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    return await seed_outbound_tenant(rw_engine, KMS)


async def cli(*args: str, env: dict[str, str] | None = None) -> Result:
    return await asyncio.to_thread(runner.invoke, app, ["smoke-call", *args], env=env)


def finish(pg, *, status: str, ended_reason: str, user_turns: int) -> None:
    deadline = time.monotonic() + 10
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        while (found := conn.execute("select id, tenant_id from app.calls where status = 'queued'").fetchone()) is None:
            assert time.monotonic() < deadline, "no intent within 10 s"
            time.sleep(0.05)
        call_id, tenant_id = found
        try:
            for seq in range(1, user_turns + 1):
                conn.execute(
                    "insert into app.call_turns (id, tenant_id, call_id, seq, role, source, spoken_text)"
                    " values (%s, %s, %s, %s, 'user', 'user', 'haan')",
                    (new_id(), tenant_id, call_id, seq),
                )
        finally:
            conn.execute(
                "update app.calls set status = %s, ended_reason = %s, latency = '{\"ttfa_ms\": 1840}' where id = %s",
                (status, ended_reason, call_id),
            )


async def placed(*args: str, status: str = "ended", ended_reason: str = "goals_met", user_turns: int = 2, pg) -> Result:
    finished = asyncio.to_thread(finish, pg, status=status, ended_reason=ended_reason, user_turns=user_turns)
    async with asyncio.timeout(60):
        result, _ = await asyncio.gather(cli(*args), finished)
    return result


def rows(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        query = "select id, requested_by_kind, requested_by_id, idempotency_key, to_e164, request from app.calls"
        return conn.execute(query).fetchall()


def dial_jobs(pg) -> list[str]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return [lock for (lock,) in conn.execute("select queueing_lock from procrastinate_jobs").fetchall()]


async def test_smoke_call_places_through_the_intent_service_and_reports(pg, cli_env, rw_engine, tenant):
    args = ("--tenant", "demo", "--to", CALLEE, "--agent", "starter", "--variables", '{"name": "Asha"}')
    result = await placed(*args, pg=pg)
    assert result.exit_code == 0, result.output
    [(call_id, kind, requester, key, to, request)] = rows(pg)
    assert result.stdout == f"call {call_id} status ended ended_reason goals_met user_turns 2 ttfa_ms 1840\n"
    assert (kind, requester, key.startswith("smoke-"), to) == ("system", None, True, CALLEE)
    assert (request["agent"], request["variables"]) == ("starter", {"name": "Asha"})
    assert dial_jobs(pg) == [f"dial:{call_id}"]


async def test_smoke_call_passes_faults_through_in_dev(pg, cli_env, rw_engine, tenant, monkeypatch):
    monkeypatch.setenv("KAHIYE_ENV", "dev")
    variables = '{"name": "Asha", "_faults": {"llm_ttft_delay_s": 5}}'
    result = await placed("--tenant", "demo", "--to", CALLEE, "--variables", variables, pg=pg)
    assert result.exit_code == 0, result.output
    [(*_, request)] = rows(pg)
    assert (request["variables"], request["faults"]["llm_ttft_delay_s"]) == ({"name": "Asha"}, 5)


async def test_smoke_call_exits_1_on_a_non_ended_terminal_status(pg, cli_env, rw_engine, tenant):
    result = await placed(
        "--tenant", "demo", "--to", CALLEE, status="not_connected", ended_reason="no_answer", user_turns=0, pg=pg
    )
    assert result.exit_code == 1
    assert result.stdout.endswith("status not_connected ended_reason no_answer user_turns 0 ttfa_ms 1840\n")


async def test_smoke_call_unknown_tenant_or_from_number_exits_1(pg, cli_env, rw_engine, tenant):
    await insert_phone_number(rw_engine, tenant.tenant_id, e164="+919000000004", released=True)
    unknown_tenant = await cli("--tenant", "nobody", "--to", CALLEE)
    unknown_number = await cli("--tenant", "demo", "--to", CALLEE, "--from", "+919000000005")
    released = await cli("--tenant", "demo", "--to", CALLEE, "--from", "+919000000004")
    unknown_agent = await cli("--tenant", "demo", "--to", CALLEE, "--agent", "nobody")
    assert [(r.exit_code, r.stderr) for r in (unknown_tenant, unknown_number, released, unknown_agent)] == [
        (1, "no tenant with slug nobody\n"),
        (1, "number not found: +919000000005\n"),
        (1, "number not found: +919000000004\n"),
        (1, "agent_not_found: agent nobody is not published\n"),
    ]
    assert rows(pg) == []


async def test_smoke_call_bad_variables_json_exits_2(pg, cli_env, tenant):
    bad_json = await cli("--tenant", "demo", "--to", CALLEE, "--variables", "{name")
    nested = await cli("--tenant", "demo", "--to", CALLEE, "--variables", '{"a": [1]}')
    bad_number = await cli("--tenant", "demo", "--to", "9000000002")
    assert [r.exit_code for r in (bad_json, nested, bad_number)] == [2, 2, 2]
    assert bad_json.stderr.startswith("--variables: invalid JSON: ")
    assert nested.stderr.startswith("variables: Value error, variable a must be a string, number or boolean")
    assert bad_number.stderr.startswith("to: String should match pattern")
    assert rows(pg) == []


async def test_smoke_call_unreachable_database_exits_1_with_the_driver_message():
    result = await cli("--tenant", "demo", "--to", CALLEE, env=CLOSED)
    assert result.exit_code == 1
    assert result.stderr.startswith('connection failed: connection to server at "127.0.0.1", port 9 failed')
    assert "unused" not in result.stderr


async def test_each_run_uses_a_fresh_idempotency_key(pg, cli_env, rw_engine, tenant):
    for _ in range(2):
        result = await placed("--tenant", "demo", "--to", CALLEE, pg=pg)
        assert result.exit_code == 0, result.output
    keys = [key for _, _, _, key, _, _ in rows(pg)]
    assert len(keys) == len(set(keys)) == 2
