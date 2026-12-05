import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from factories import CONFIG_HASH, insert_call, insert_tenant
from sqlalchemy import insert
from typer.testing import CliRunner, Result

from kahiye.cli import app
from kahiye.contracts import TurnProfile
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import CallEvent, CallSnapshot, CallTurn
from kahiye.postcall.turn_report import EventView, TurnRowView, load_rows

runner = CliRunner()
FIXTURE = Path(__file__).parents[1] / "fixtures" / "compiled" / "pstn_c_call_27a06c4.json"
COMPILED = json.loads(FIXTURE.read_text())
DAY = datetime(2026, 10, 6, tzinfo=UTC)
TIMING = {
    "latency_ms": 1400,
    "ended_by": "ExternalUserTurnStopStrategy",
    "speech_end_to_final_ms": 180,
    "fallback": False,
}


def compiled(*, name: str = "pstn_c", faults: dict[str, Any] | None = None, **config: Any) -> dict[str, Any]:
    profile = COMPILED["turn_profile"]
    return COMPILED | {
        "turn_profile": profile | {"name": name, "config": profile["config"] | {"name": name} | config},
        "policies": COMPILED["policies"] | {"faults": faults},
    }


async def seed_call(engine, tenant_id: UUID, snapshot: dict[str, Any], *, at: datetime = DAY, **columns: Any) -> UUID:
    call_id = await insert_call(
        engine, tenant_id, status="ended", requested_at=at, ended_at=at, latency={"turn_p50": 1400}, **columns
    )
    async with tenant_tx(engine, tenant_id) as conn:
        await conn.execute(
            insert(CallSnapshot).values(
                call_id=call_id, tenant_id=tenant_id, compiled=snapshot, config_hash=CONFIG_HASH, plan_schema_version=1
            )
        )
        ids = {"tenant_id": tenant_id, "call_id": call_id}
        await conn.execute(
            insert(CallTurn),
            [
                ids
                | {
                    "id": new_id(),
                    "seq": 2,
                    "role": "assistant",
                    "source": "llm",
                    "spoken_text": "ji.",
                    "t_start_ms": 2000,
                    "t_end_ms": 2600,
                },
                ids
                | {
                    "id": new_id(),
                    "seq": 1,
                    "role": "user",
                    "source": "user",
                    "spoken_text": "haan ji",
                    "t_start_ms": 500,
                    "t_end_ms": 1200,
                },
            ],
        )
        await conn.execute(
            insert(CallEvent).values(ids | {"id": new_id(), "seq": 1, "type": "turn_timing", "payload": TIMING})
        )
    return call_id


async def test_turn_report_loads_rows_for_one_tenant_since_a_date(rw_engine):
    ours, theirs = await insert_tenant(rw_engine, slug="demo"), await insert_tenant(rw_engine, slug="other")
    old = await seed_call(rw_engine, ours.tenant_id, compiled(), at=datetime(2026, 10, 5, 23, tzinfo=UTC))
    plain = await seed_call(rw_engine, ours.tenant_id, compiled(), is_test=True)
    faulted = await seed_call(rw_engine, ours.tenant_id, compiled(faults={"stt_fail_after_s": 20}))
    await seed_call(rw_engine, theirs.tenant_id, compiled())
    rows = await load_rows(rw_engine, ours.tenant_id, DAY)
    assert old not in [row.call_id for row in rows]
    assert [(row.call_id, row.profile_name, row.profile_version, row.faulted, row.is_test) for row in rows] == [
        (plain, "pstn_c", 1, False, True),
        (faulted, "pstn_c", 1, True, False),
    ]
    assert rows[0].profile_hash == COMPILED["turn_profile"]["hash"]
    assert rows[0].latency == {"turn_p50": 1400}
    assert rows[0].turns == [
        TurnRowView(1, "user", "user", "haan ji", False, 500, 1200),
        TurnRowView(2, "assistant", "llm", "ji.", False, 2000, 2600),
    ]
    assert rows[0].events == [EventView(1, "turn_timing", TIMING)]


async def test_report_reads_the_hash_as_stored_never_revalidating(rw_engine):
    tenant = await insert_tenant(rw_engine, slug="demo")
    stale = compiled(vad={"retired_field": True})
    stale["turn_profile"]["hash"] = "sha256:" + "d" * 64
    call_id = await seed_call(rw_engine, tenant.tenant_id, stale)
    [row] = await load_rows(rw_engine, tenant.tenant_id, DAY)
    assert (row.call_id, row.profile_name, row.profile_hash) == (call_id, "pstn_c", "sha256:" + "d" * 64)


async def cli(*args: str) -> Result:
    return await asyncio.to_thread(runner.invoke, app, list(args))


async def test_turn_profile_export_renames_the_override(rw_engine, cli_env):
    tenant = await insert_tenant(rw_engine, slug="demo")
    override = compiled(
        name="pstn_c+override", barge_in=COMPILED["turn_profile"]["config"]["barge_in"] | {"min_words": 1}
    )
    call_id = await seed_call(rw_engine, tenant.tenant_id, override)
    result = await cli("turn-profile", "export", "--tenant", "demo", "--call", str(call_id), "--name", "pstn_v1")
    assert result.exit_code == 0, result.stderr
    exported = TurnProfile.model_validate_json(result.stdout)
    assert (exported.name, exported.version, exported.barge_in.min_words) == ("pstn_v1", 1, 1)
    assert result.stdout == json.dumps(exported.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"
    assert list(json.loads(result.stdout))[:3] == ["name", "version", "vad"]
    unknown = new_id()
    missing = await cli("turn-profile", "export", "--tenant", "demo", "--call", str(unknown), "--name", "pstn_v1")
    assert (missing.exit_code, missing.stderr) == (1, f"no call with a snapshot: {unknown}\n")


async def test_turn_report_writes_the_markdown(rw_engine, cli_env, tmp_path):
    tenant = await insert_tenant(rw_engine, slug="demo")
    await seed_call(rw_engine, tenant.tenant_id, compiled())
    out = tmp_path / "report.md"
    result = await cli("turn-report", "--tenant", "demo", "--since", "2026-10-06", "--out", str(out))
    assert (result.exit_code, result.stdout) == (0, f"wrote {out}: 1 group, 0 excluded\n")
    assert "| pstn_c v1 174d1458584e | 1 | 0 | 1 | 1400 | 1400 |" in out.read_text()
    unknown = await cli("turn-report", "--tenant", "nobody", "--since", "2026-10-06")
    assert (unknown.exit_code, unknown.stderr) == (1, "no tenant with slug nobody\n")
