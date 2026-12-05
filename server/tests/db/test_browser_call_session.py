import asyncio
from typing import Any

import pytest
import respx
from browser_peer import FakeBrowser
from compile_fixtures import compile_inputs
from engine_harness import SeededTenant, browser_call, engine_deps, engine_settings, seed_inbound_tenant
from factories import heartbeat
from pipecat_strict import PIPECAT_STRICT
from sqlalchemy import select

from kahiye.compiler import compile_call
from kahiye.contracts import AgentConfig, CompiledCall
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms
from kahiye.core.models.integrations import WebhookDelivery
from kahiye.core.models.runtime import Call, CallEvent
from kahiye.core.models.telephony import DncEntry
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeTurn
from kahiye.engine.session import run_call
from kahiye.tenants.integrations import create_webhook_integration

pytestmark = PIPECAT_STRICT
KMS = LocalKms(bytes(range(32)))
FRONT_DESK = {"label": "Front desk", "e164": "+919000000005", "hours": "24x7"}


@pytest.fixture
async def deps(pg):
    async with engine_deps(engine_settings(pg)) as deps:
        yield deps


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    await heartbeat(rw_engine, "local", cap=6)
    return await seed_inbound_tenant(rw_engine, KMS)


@pytest.fixture(autouse=True)
def no_outbound_http():
    with respx.mock(assert_all_called=False) as mock:
        yield mock
    assert mock.calls.call_count == 0


def web_plan(tenant: SeededTenant, **agent: Any) -> CompiledCall:
    config = AgentConfig.model_validate(compile_inputs().agent.model_dump(mode="json") | agent)
    inputs = compile_inputs(
        call_id=new_id(),
        tenant_id=tenant.tenant_id,
        direction="web",
        is_test=True,
        recording_default="off",
        agent_version_id=tenant.agent_version_id,
        persona_version_id=tenant.persona_version_id,
        agent=config,
    )
    return compile_call(inputs)


async def run_browser_call(deps, tenant: SeededTenant, plan: CompiledCall, script: FakeScript) -> Any:
    deps.providers = FakeProviders(script)
    claimed, media, browser = await browser_call(deps, plan)
    try:
        run = asyncio.create_task(run_call(deps, media, claimed))
        await talk(deps, tenant, plan, browser)
        async with asyncio.timeout(20):
            await run
    finally:
        await browser.close()
    async with tenant_tx(deps.db, tenant.tenant_id) as conn:
        return (await conn.execute(select(Call).where(Call.id == plan.call.id))).one()


async def talk(deps, tenant: SeededTenant, plan: CompiledCall, browser: FakeBrowser) -> None:
    for _ in range(100):
        if await events(deps, tenant, plan, "disclosure_played"):
            break
        await asyncio.sleep(0.2)
    else:
        raise TimeoutError("the disclosure never played")
    await asyncio.sleep(0.5)
    await browser.speak(1.0)


async def events(deps, tenant: SeededTenant, plan: CompiledCall, kind: str) -> list[dict[str, Any]]:
    async with tenant_tx(deps.db, tenant.tenant_id) as conn:
        query = select(CallEvent.payload).where(CallEvent.call_id == plan.call.id, CallEvent.type == kind)
        return list((await conn.scalars(query.order_by(CallEvent.seq))).all())


async def test_browser_transfer_is_simulated_and_leaves_no_next_action(deps, tenant):
    plan = web_plan(tenant, transfer={"targets": [FRONT_DESK]}, tools={"builtins": {"transfer_to_human": True}})
    turn = FakeTurn(tool=("transfer_to_human", {"target": "Front desk"}))
    row = await run_browser_call(deps, tenant, plan, FakeScript(transcripts=["insaan se baat"], replies=[turn]))
    assert (row.status, row.ended_reason, row.next_action, row.is_test) == ("ended", "transfer", None, True)
    assert await events(deps, tenant, plan, "transfer") == [
        {"target": "Front desk", "outcome": "simulated", "status_code": None}
    ]
    assert await events(deps, tenant, plan, "stream_stop") == []


async def test_browser_escalation_sends_no_webhook(deps, tenant):
    await create_webhook_integration(
        deps.db, KMS, tenant.tenant_id, url="https://hooks.example.test/kahiye", events=["call.escalated"]
    )
    plan = web_plan(tenant, escalation={"enabled": True, "warm_transfer": True})
    turn = FakeTurn(tool=("escalate", {"reason": "pain"}))
    row = await run_browser_call(deps, tenant, plan, FakeScript(transcripts=["dard hai"], replies=[turn]))
    assert row.ended_reason == "escalated"
    assert [payload["outcome"] for payload in await events(deps, tenant, plan, "escalation")] == ["failed"]
    async with tenant_tx(deps.db, tenant.tenant_id) as conn:
        assert (await conn.scalars(select(WebhookDelivery.id))).all() == []


async def test_browser_opt_out_writes_no_dnc(deps, tenant):
    plan = web_plan(tenant)
    turn = FakeTurn(tool=("opt_out", {}))
    row = await run_browser_call(deps, tenant, plan, FakeScript(transcripts=["calls mat karo"], replies=[turn]))
    assert row.ended_reason == "opt_out"
    assert await events(deps, tenant, plan, "dnc_skipped") == [{"reason": "test_call"}]
    async with tenant_tx(deps.db, tenant.tenant_id) as conn:
        assert (await conn.scalars(select(DncEntry.id))).all() == []
