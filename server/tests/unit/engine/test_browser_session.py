import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from browser_peer import FakeBrowser
from call_driver import CREDS, START, Carrier, session_deps
from compile_fixtures import compile_inputs
from pipecat_strict import PIPECAT_STRICT
from structlog.testing import capture_logs

import kahiye.engine.session as session_module
from kahiye.compiler import compile_call
from kahiye.contracts import AgentConfig, CompiledCall
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeTurn
from kahiye.engine.line import BrowserLine, PlivoLine, line_for
from kahiye.engine.media import WebRTCMedia, WebRTCMeter, WebRTCPeers
from kahiye.engine.record import EventRow
from kahiye.engine.session import CallSession
from kahiye.engine.socket import ClaimedCall

pytestmark = PIPECAT_STRICT
FRONT_DESK = {"label": "Front desk", "e164": "+919000000005", "hours": "24x7"}
URGENT = {"label": "Urgent", "e164": "+919000000004", "hours": "24x7", "urgent": True}


def web_plan(recording: str = "off", **agent: Any) -> CompiledCall:
    config = AgentConfig.model_validate(compile_inputs().agent.model_dump(mode="json") | agent)
    return compile_call(compile_inputs(direction="web", is_test=True, recording_default=recording, agent=config))


TRANSFER_PLAN = web_plan(transfer={"targets": [FRONT_DESK]}, tools={"builtins": {"transfer_to_human": True}})
PLAN = web_plan()


class Speech:
    async def synthesise(self, text: str, locale: str, voice: Any) -> bytes:
        return b"\x20\xa0" * 800


@dataclass
class Stores:
    finished: list[dict[str, Any]] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    dnc: list[dict[str, Any]] = field(default_factory=list)
    alerts: list[EventRow] = field(default_factory=list)
    deliveries: list[dict[str, Any]] = field(default_factory=list)
    discarded: list[Any] = field(default_factory=list)
    uploads: list[Any] = field(default_factory=list)


@pytest.fixture(autouse=True)
def stores(monkeypatch) -> Stores:
    stores = Stores()

    async def flush(*args: Any, **kwargs: Any) -> bool:
        return True

    async def finish_call(db: Any, jobs: Any, **fields: Any) -> None:
        stores.finished.append(fields)

    async def commit_next_action(db: Any, **row: Any) -> None:
        stores.actions.append(row)

    async def write_dnc(db: Any, **row: Any) -> None:
        stores.dnc.append(row)

    async def write_event_now(db: Any, *, tenant_id: Any, call_id: Any, row: EventRow) -> None:
        stores.alerts.append(row)

    async def escalate_delivery(db: Any, jobs: Any, **fields: Any) -> list:
        stores.deliveries.append(fields)
        return []

    async def nothing(*args: Any, **kwargs: Any) -> None:
        pass

    async def mark_recording_discarded(db: Any, *, tenant_id: Any, call_id: Any) -> None:
        stores.discarded.append(call_id)

    async def upload_recording(deps: Any, **fields: Any) -> None:
        stores.uploads.append(fields)

    for name, fake in {
        "flush": flush,
        "finish_call": finish_call,
        "commit_next_action": commit_next_action,
        "write_dnc": write_dnc,
        "write_event_now": write_event_now,
        "escalate_delivery": escalate_delivery,
        "mark_recording_discarded": mark_recording_discarded,
        "upload_recording": upload_recording,
        "defer_prerender": nothing,
    }.items():
        monkeypatch.setattr(session_module, name, fake)
    return stores


@dataclass
class Browsed:
    session: CallSession
    browser: FakeBrowser
    carrier: Carrier
    logs: list[Any] = field(default_factory=list)

    def events(self, kind: str) -> list[dict[str, Any]]:
        return [event.payload for event in self.session.record.events if event.type == kind]

    def logged(self, event: str) -> list[Any]:
        return [log for log in self.logs if log["event"] == event]

    def spoken(self) -> list[str]:
        return [turn.spoken_text for turn in self.session.record.turns if turn.role == "assistant"]


async def browser_session(
    compiled: CompiledCall,
    script: FakeScript,
    caller: Callable[[Browsed], Awaitable[None]],
    *,
    connect: bool = True,
    peers: WebRTCPeers | None = None,
) -> Browsed:
    peers, browser, carrier = WebRTCPeers() if peers is None else peers, FakeBrowser(), Carrier()
    offered_at = datetime.now(UTC)
    try:
        connection, answer = await peers.open(await browser.offer(), call_id=compiled.call.id, ice_servers=[])
        if connect:
            await browser.accept(answer)
        call = ClaimedCall(
            compiled.call.id, compiled.call.tenant_id, None, compiled, None, offered_at, offered_at, 0, None
        )
        deps = session_deps(adapter=carrier, speech=Speech(), providers=FakeProviders(script), background=set())
        session = CallSession(cast(Any, deps), WebRTCMedia(connection, True, WebRTCMeter()), call)
        browsed = Browsed(session, browser, carrier)
        with capture_logs() as logs:
            run = asyncio.create_task(session.run())
            try:
                async with asyncio.timeout(30):
                    await asyncio.gather(asyncio.shield(run), caller(browsed))
            finally:
                if not run.done():
                    run.cancel()
                    await asyncio.gather(run, return_exceptions=True)
        browsed.logs = logs
        return browsed
    finally:
        await browser.close()
        await peers.close_all()


async def heard_disclosure(browsed: Browsed) -> None:
    for _ in range(300):
        if browsed.events("disclosure_played"):
            break
        await asyncio.sleep(0.05)
    else:
        raise TimeoutError("the disclosure never played")
    await asyncio.sleep(0.5)


async def speaks(browsed: Browsed) -> None:
    await heard_disclosure(browsed)
    await browsed.browser.speak(1.0)


def untouched(carrier: Carrier) -> bool:
    return (carrier.transfers, carrier.hangups, carrier.stops) == ([], [], [])


async def test_browser_transfer_is_simulated_and_ends_transfer(stores: Stores):
    turn = FakeTurn(tool=("transfer_to_human", {"target": "Front desk"}))
    script = FakeScript(transcripts=["kisi insaan se baat karni hai"], replies=[turn])
    browsed = await browser_session(TRANSFER_PLAN, script, speaks)
    assert browsed.events("transfer") == [{"target": "Front desk", "outcome": "simulated", "status_code": None}]
    assert [row["ended_reason"] for row in stores.finished] == ["transfer"]
    assert browsed.spoken()[-1] == TRANSFER_PLAN.fixed_texts["hi-IN"]["transfer_line"].text
    assert untouched(browsed.carrier) and stores.actions == []
    assert browsed.events("stream_stop") == []


async def test_browser_escalation_without_target_alerts_and_ends(stores: Stores):
    plan = web_plan(escalation={"enabled": True, "warm_transfer": True})
    script = FakeScript(transcripts=["seene mein dard hai"], replies=[FakeTurn(tool=("escalate", {"reason": "pain"}))])
    browsed = await browser_session(plan, script, speaks)
    assert [row["ended_reason"] for row in stores.finished] == ["escalated"]
    assert [delivery["is_test"] for delivery in stores.deliveries] == [True]
    assert [row.payload["outcome"] for row in stores.alerts] == ["failed"]
    assert untouched(browsed.carrier) and stores.actions == []
    levels = [(log["event"], log["log_level"]) for log in browsed.logs if log["event"].startswith("escalation_")]
    assert ("escalation_paged", "info") in levels and ("escalation_target_missing", "info") in levels
    assert all(level != "error" for _, level in levels)


async def test_browser_escalation_to_a_target_is_simulated(stores: Stores):
    plan = web_plan(escalation={"enabled": True, "warm_transfer": True}, transfer={"targets": [URGENT]})
    script = FakeScript(transcripts=["seene mein dard hai"], replies=[FakeTurn(tool=("escalate", {"reason": "pain"}))])
    browsed = await browser_session(plan, script, speaks)
    assert [row["ended_reason"] for row in stores.finished] == ["escalated"]
    assert browsed.events("transfer") == [{"target": "Urgent", "outcome": "simulated", "status_code": None}]
    assert [row.payload["outcome"] for row in stores.alerts] == ["simulated"]
    assert [delivery["is_test"] for delivery in stores.deliveries] == [True]
    assert browsed.spoken()[-1] == plan.fixed_texts["hi-IN"]["escalation_handoff"].text
    assert untouched(browsed.carrier) and stores.actions == []


async def test_browser_opt_out_skips_dnc(stores: Stores):
    script = FakeScript(transcripts=["mujhe aage se calls nahi chahiye"], replies=[FakeTurn(tool=("opt_out", {}))])
    browsed = await browser_session(PLAN, script, speaks)
    assert [row["ended_reason"] for row in stores.finished] == ["opt_out"]
    assert stores.dnc == [] and browsed.session.dnc_retry is None
    assert browsed.events("dnc_skipped") == [{"reason": "test_call"}]
    assert [log["log_level"] for log in browsed.logged("dnc_skipped")] == ["info"]
    assert browsed.spoken()[-1] == PLAN.fixed_texts["hi-IN"]["opt_out_confirmation"].text


async def test_browser_call_never_hangs_up_a_carrier(stores: Stores):
    script = FakeScript(transcripts=["bas itna hi"], replies=[FakeTurn(tool=("end_call", {"reason": "goals_met"}))])
    browsed = await browser_session(PLAN, script, speaks)
    assert [row["ended_reason"] for row in stores.finished] == ["goals_met"]
    assert isinstance(browsed.session.line, BrowserLine) and untouched(browsed.carrier)
    assert browsed.logged("call_hangup_failed") == []


async def test_disconnect_before_connect_ends_other(stores: Stores):
    async def walks_away(browsed: Browsed) -> None:
        await browsed.browser.close()

    peers = WebRTCPeers(connect_timeout_s=0.5)
    browsed = await browser_session(PLAN, FakeScript(), walks_away, connect=False, peers=peers)
    assert browsed.session.connected is False
    assert browsed.events("webrtc_not_connected") == [{}]
    assert [row["ended_reason"] for row in stores.finished] == ["other"]
    assert browsed.events("disclosure_played") == [] and untouched(browsed.carrier)


async def test_browser_ttfa_counts_from_the_offer(stores: Stores):
    async def hears_then_hangs_up(browsed: Browsed) -> None:
        await heard_disclosure(browsed)
        async with asyncio.timeout(5):
            await browsed.browser.heard.wait()
        await browsed.browser.close()

    browsed = await browser_session(PLAN, FakeScript(), hears_then_hangs_up)
    [finished] = stores.finished
    latency, call = finished["latency"], browsed.session.call
    first_play_at = browsed.session.handle.meter.first_play_at
    assert first_play_at is not None and browsed.session.connected is True
    assert abs(latency["ttfa_ms"] - (first_play_at - call.answered_at.timestamp()) * 1000) <= 20
    assert "interruptions" not in latency and "media_in_per_s_p5" not in latency
    assert finished["ended_reason"] == "callee_hangup"


async def test_phone_session_still_uses_plivo_line():
    deps = session_deps(adapter=Carrier())
    now = datetime.now(UTC)
    phone = compile_call(compile_inputs())
    call = ClaimedCall(phone.call.id, phone.call.tenant_id, START.call_id, phone, CREDS, now, now, None, START)
    line = line_for(deps, call)
    assert isinstance(line, PlivoLine) and line.simulated is False
    assert (line.adapter, line.creds, line.carrier_call_id) == (deps.adapter, CREDS, START.call_id)
    web = ClaimedCall(PLAN.call.id, PLAN.call.tenant_id, None, PLAN, None, now, now, 0, None)
    assert isinstance(line_for(deps, web), BrowserLine) and line_for(deps, web).simulated is True


@pytest.mark.parametrize("listens_s", [0.0, 1.5])
async def test_browser_disclosure_heard_rule_holds(stores: Stores, listens_s: float):
    async def hangs_up(browsed: Browsed) -> None:
        for _ in range(300):
            if browsed.events("disclosure_played"):
                break
            await asyncio.sleep(0.01)
        else:
            raise TimeoutError("the disclosure never played")
        await asyncio.sleep(listens_s)
        await browsed.browser.close()

    browsed = await browser_session(web_plan(recording="on"), FakeScript(), hangs_up)
    heard = listens_s > 0
    assert browsed.session.disclosure_heard() is heard
    assert browsed.events("recording_discarded") == ([] if heard else [{"reason": "no_disclosure"}])
    assert len(stores.discarded) == (0 if heard else 1)
    assert [row["ended_reason"] for row in stores.finished] == ["callee_hangup"]
