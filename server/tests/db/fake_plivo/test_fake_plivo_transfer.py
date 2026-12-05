import asyncio
import json
from typing import Any
from urllib.parse import urlencode, urlsplit

import procrastinate
from engine_harness import SeededTenant
from factories import PLIVO_AUTH_ID
from pipecat_strict import PIPECAT_STRICT
from plivo_forms import sign_upgrade
from plivo_sim import events, jobs, say, slots, until_playing, until_quiet, until_row
from sqlalchemy import select, update
from test_fake_plivo_inbound import CALL_UUID, Harness, answered, harness, tenant

from kahiye.compiler import load_platform_texts
from kahiye.core.audit import SYSTEM
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.integrations import WebhookDelivery
from kahiye.core.models.telephony import PhoneNumber
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.jobs import app as jobs_app
from kahiye.telephony.plivo.applications import PLIVO_API_BASE
from kahiye.tenants import configs
from kahiye.tenants.integrations import create_webhook_integration

pytestmark = PIPECAT_STRICT
__all__ = ["harness", "tenant"]
TRANSFER = f"{PLIVO_API_BASE}/v1/Account/{PLIVO_AUTH_ID}/Call/{CALL_UUID}/"
TARGET = {"label": "Front desk", "e164": "+919000000005", "hours": "24x7"}
URGENT = {"label": "Urgent", "e164": "+919000000004", "hours": "24x7", "urgent": True}


async def publish_agent(pg, rw_engine, tenant: SeededTenant, **fields: Any) -> None:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    async with jobs_app.with_connector(connector).open_async() as job_app:
        [starter] = await configs.list_configs(rw_engine, tenant.tenant_id, "agent")
        draft = starter.draft_config | fields
        await configs.put_draft(
            rw_engine, tenant.tenant_id, "agent", starter.id, if_match=1, config=draft, actor=SYSTEM
        )
        platform = load_platform_texts()
        await configs.publish(
            rw_engine, job_app, tenant.tenant_id, "agent", starter.id, if_match=2, platform=platform, actor=SYSTEM
        )


async def fetch_xml(harness: Harness, replica: str, xml_url: str) -> Any:
    path, query = urlsplit(xml_url).path, urlencode({"CallUUID": CALL_UUID, "Direction": "inbound"})
    headers = sign_upgrade(f"{xml_url}?{query}")
    return await harness.sim.http.get(f"http://127.0.0.1:{harness.sim.ports[replica]}{path}?{query}", headers=headers)


async def test_fake_plivo_transfer_scenario(pg, rw_engine, tenant, harness):
    await publish_agent(
        pg, rw_engine, tenant, transfer={"targets": [TARGET]}, tools={"builtins": {"transfer_to_human": True}}
    )
    transfers = harness.plivo.post(TRANSFER).respond(202, json={"message": "call transferred", "api_id": "x"})
    turn = FakeTurn(tool=("transfer_to_human", {"target": "Front desk"}))
    harness.use(FakeScript(transcripts=["kisi insaan se baat karni hai"], replies=[turn]))
    replica, path, _ = await answered(harness)
    sock = await harness.sim.connect(path)
    await sock.send_start(CALL_UUID)
    await until_playing(sock, 0)
    await until_quiet(sock)
    await say(sock, "haan_bataiye")
    row = await until_row(rw_engine, tenant, lambda row: row.status == "ended")
    async with asyncio.timeout(5):
        await sock.ws.wait_closed()
    body = json.loads(transfers.calls.last.request.content)
    assert (transfers.call_count, harness.hangups.call_count) == (1, 0)
    assert (body["legs"], body["aleg_method"]) == ("aleg", "GET")
    assert body["aleg_url"].startswith("https://voice.example.test/plivo/transfer-xml/")
    assert (row.ended_reason, row.next_action) == (
        "transfer",
        {"kind": "transfer", "label": "Front desk", "e164": "+919000000005", "caller_id_e164": "+919000000001"},
    )
    assert ("transfer", {"target": "Front desk", "outcome": "connected", "status_code": 202}) in await events(
        rw_engine, tenant
    )
    xml = await fetch_xml(harness, replica, body["aleg_url"])
    assert xml.status_code == 200 and '<Dial callerId="919000000001"><Number>919000000005</Number></Dial>' in xml.text
    assert (await harness.sim.hangup(CALL_UUID, BillDuration="42")).status_code == 200
    row = await until_row(rw_engine, tenant, lambda row: row.billable_seconds == 42)
    assert (row.ended_reason, row.post_call_status) == ("transfer", "pending")
    assert slots(pg) == [(replica, "completed")]
    assert [job for job in jobs(pg) if job[0] == "postcall"] == [("postcall", "todo")]


async def test_fake_plivo_escalation_scenario(pg, rw_engine, tenant, harness):
    await publish_agent(pg, rw_engine, tenant, escalation={"enabled": True}, transfer={"targets": [URGENT]})
    kms, url = LocalKms(bytes(range(32))), "https://hooks.example.test/kahiye"
    await create_webhook_integration(rw_engine, kms, tenant.tenant_id, url=url, events=["call.escalated"])
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        number = PhoneNumber.id == tenant.phone_number_id
        await conn.execute(update(PhoneNumber).where(number).values(test_faults={"drop_tool_calls": ["escalate"]}))
    transfers = harness.plivo.post(TRANSFER).respond(202, json={"message": "call transferred", "api_id": "x"})
    long = "pehli baat yeh hai. doosri baat yeh hai. teesri baat yeh hai. chauthi baat yeh hai."
    turn = FakeTurn(long, tool=("escalate", {"reason": "breathless"}))
    harness.use(FakeScript(transcripts=["haan bataiye", "saans nahi aa rahi, jaldi kuch karo"], replies=[turn]))
    replica, path, _ = await answered(harness)
    sock = await harness.sim.connect(path)
    await sock.send_start(CALL_UUID)
    await until_playing(sock, 0)
    await until_quiet(sock)
    await say(sock, "haan_bataiye")
    await until_playing(sock, len(sock.events("playAudio")))
    await say(sock, "ruko_ruko")
    row = await until_row(rw_engine, tenant, lambda row: row.status == "ended")
    async with asyncio.timeout(5):
        await sock.ws.wait_closed()
    assert (transfers.call_count, harness.hangups.call_count, row.ended_reason) == (1, 0, "escalated")
    recorded = await events(rw_engine, tenant)
    [escalation] = [payload for kind, payload in recorded if kind == "escalation"]
    assert (escalation["source"], escalation["phrase"], escalation["outcome"]) == (
        "phrase",
        "saans nahi aa rahi",
        "connected",
    )
    assert [payload["name"] for kind, payload in recorded if kind == "fault_injected"] == ["escalate"]
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert (await conn.execute(select(WebhookDelivery.queue))).scalars().all() == ["urgent"]
    assert [job for job in jobs(pg) if job[0] == "deliver"] == [("deliver", "todo")]
