import asyncio
from typing import Any

import httpx
import pytest
from call_driver import Carrier, Driven, clip, drive_session, events, logged, session_deps, spoken, until, until_closed
from compile_fixtures import compile_inputs
from pipecat.frames.frames import Frame, InterruptionFrame
from pipecat_strict import PIPECAT_STRICT

import kahiye.engine.session as session_module
from kahiye.compiler import compile_call
from kahiye.contracts import AgentConfig, CompiledCall
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.engine.record import EventRow
from kahiye.telephony.plivo.applications import PlivoApiError

pytestmark = PIPECAT_STRICT
URGENT = {"label": "Urgent", "e164": "+919000000004", "hours": "24x7", "urgent": True}


def escalation_plan(warm_transfer: bool = True) -> CompiledCall:
    agent = compile_inputs().agent.model_dump(mode="json") | {
        "escalation": {"enabled": True, "warm_transfer": warm_transfer},
        "transfer": {"targets": [URGENT]},
    }
    return compile_call(compile_inputs(agent=AgentConfig.model_validate(agent)))


PLAN = escalation_plan()
TEXTS = PLAN.fixed_texts["hi-IN"]
REASON = FakeTurn(tool=("escalate", {"reason": "chest pain"}))


class Alerts:
    def __init__(self) -> None:
        self.rows: list[EventRow] = []
        self.deliveries: list[dict[str, Any]] = []


@pytest.fixture
def alerts(monkeypatch) -> Alerts:
    alerts = Alerts()

    async def commit_next_action(db: Any, **row: Any) -> None:
        pass

    async def write_event_now(db: Any, *, tenant_id: Any, call_id: Any, row: EventRow) -> None:
        alerts.rows.append(row)

    async def escalate_delivery(db: Any, jobs: Any, **fields: Any) -> list:
        alerts.deliveries.append(fields)
        return []

    monkeypatch.setattr(session_module, "commit_next_action", commit_next_action)
    monkeypatch.setattr(session_module, "write_event_now", write_event_now)
    monkeypatch.setattr(session_module, "escalate_delivery", escalate_delivery)
    return alerts


async def ask(driven: Driven) -> None:
    await driven.media.send_silence(0.3)
    await driven.media.send_audio(clip("haan_bataiye"))
    await until_closed(driven)


def escalation(alerts: Alerts) -> list[dict[str, Any]]:
    return [row.payload for row in alerts.rows if row.type == "escalation"]


async def test_escalate_tool_transfers_with_the_handoff_line(alerts):
    carrier = Carrier()
    script = FakeScript(transcripts=["seene mein dard hai"], replies=[REASON])
    driven = await drive_session(PLAN, script, ask, deps=session_deps(adapter=carrier))
    assert len(carrier.transfers) == 1 and spoken(driven)[-1] == TEXTS["escalation_handoff"].text
    assert escalation(alerts) == [
        {"source": "tool", "reason": "chest pain", "phrase": None, "target": "Urgent", "outcome": "connected"}
    ]
    [row], call = alerts.rows, driven.session.call
    assert alerts.deliveries == [
        {"tenant_id": call.tenant_id, "call_id": call.call_id, "event_seq": row.seq, "is_test": False}
    ]
    [paged] = logged(driven, "escalation_paged")
    assert paged["log_level"] == "error" and driven.ends == ["escalated"]


async def test_escalate_phrase_transfers_with_the_handoff_line(alerts):
    carrier = Carrier()
    script = FakeScript(transcripts=["jaldi ambulance bulao"], replies=[FakeTurn("ji.")])
    driven = await drive_session(PLAN, script, ask, deps=session_deps(adapter=carrier))
    assert len(carrier.transfers) == 1 and TEXTS["escalation_handoff"].text in spoken(driven)
    assert escalation(alerts) == [
        {"source": "phrase", "reason": None, "phrase": "ambulance", "target": "Urgent", "outcome": "connected"}
    ]
    assert events(driven, "phrase_detected") == [{"set": "escalation", "phrase": "ambulance"}]
    assert driven.ends == ["escalated"]


async def test_warm_transfer_false_transfers_at_once_with_no_line(alerts):
    carrier = Carrier()
    plan = escalation_plan(warm_transfer=False)
    script = FakeScript(transcripts=["seene mein dard hai"], replies=[REASON])
    driven = await drive_session(plan, script, ask, deps=session_deps(adapter=carrier))
    assert len(carrier.transfers) == 1 and driven.ends == ["escalated"]
    assert TEXTS["escalation_handoff"].text not in spoken(driven)


@pytest.mark.parametrize(
    "failure", [httpx.ReadTimeout("timed out"), PlivoApiError(503, "unavailable")], ids=["timeout", "non-2xx"]
)
async def test_failed_transfer_plays_escalation_alerted_and_still_sends_the_webhook(alerts, failure):
    carrier = Carrier(fail=failure)
    script = FakeScript(transcripts=["seene mein dard hai"], replies=[REASON])
    driven = await drive_session(PLAN, script, ask, deps=session_deps(adapter=carrier))
    assert carrier.transfers == [] and spoken(driven)[-1] == TEXTS["escalation_alerted"].text
    assert [payload["outcome"] for payload in escalation(alerts)] == ["failed"] and len(alerts.deliveries) == 1
    assert driven.ends == ["escalated"] and driven.media.closed.is_set()
    assert not logged(driven, "pipeline_hard_cancelled")


async def test_escalate_preempts_a_farewell_and_runs_once(alerts):
    carrier = Carrier()
    results: list[dict[str, Any]] = []
    script = FakeScript(transcripts=["theek hai"], replies=[FakeTurn(tool=("end_call", {"reason": "goals_met"}))])

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("theek_hai"))
        await until(driven, lambda: driven.session.reason == "goals_met")
        results.append(await driven.session.escalate(None, "behosh", "phrase"))
        results.append(await driven.session.escalate("again", None, "tool"))
        await until_closed(driven)

    driven = await drive_session(PLAN, script, caller, deps=session_deps(adapter=carrier))
    assert results == [{"status": "escalated"}, {"status": "escalated"}]
    assert len(carrier.transfers) == 1 and len(escalation(alerts)) == 1 and driven.ends == ["escalated"]


async def test_escalation_interrupts_before_it_mutes_the_caller(alerts):
    carrier = Carrier()
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji " * 150)])

    async def caller(driven: Driven) -> None:
        queue_frame = driven.handle.worker.queue_frame

        async def behind_caller_audio(frame: Frame) -> None:
            if isinstance(frame, InterruptionFrame):
                await driven.media.send_silence(0.2)
            await queue_frame(frame)

        driven.handle.worker.queue_frame = behind_caller_audio  # type: ignore[method-assign]
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("haan_bataiye"))
        await until(driven, lambda: bool(driven.media.events("playAudio")))
        await driven.session.escalate(None, "behosh", "phrase")
        assert driven.handle.injector.interrupted.is_set()
        await until_closed(driven)

    driven = await drive_session(PLAN, script, caller, deps=session_deps(adapter=carrier))
    assert len(carrier.transfers) == 1 and driven.ends == ["escalated"]
    assert spoken(driven)[-1] == TEXTS["escalation_handoff"].text


async def test_escalate_while_degraded_still_transfers(alerts):
    carrier = Carrier()

    async def degrade_then_escalate(driven: Driven) -> None:
        await driven.session.degrade("tts lost")
        await driven.session.escalate(None, "emergency", "phrase")

    driven = await drive_session(
        PLAN, FakeScript(), until_closed, on_connected=degrade_then_escalate, deps=session_deps(adapter=carrier)
    )
    assert len(carrier.transfers) == 1 and driven.ends == ["escalated"]
    assert [payload["outcome"] for payload in escalation(alerts)] == ["connected"]


FRONT = {"label": "Front desk", "e164": "+919000000005", "hours": "24x7"}
BOTH = compile_call(
    compile_inputs(
        agent=AgentConfig.model_validate(
            compile_inputs().agent.model_dump(mode="json")
            | {
                "escalation": {"enabled": True, "warm_transfer": True},
                "transfer": {"targets": [FRONT, URGENT]},
                "tools": {"builtins": {"transfer_to_human": True}},
            }
        )
    )
)


class OneAtATime(Carrier):
    def __init__(self, **fields: Any) -> None:
        super().__init__(**fields)
        self.live = self.peak = 0

    async def transfer(self, creds: Any, carrier_call_id: str, xml_url: str) -> int:
        self.live += 1
        self.peak = max(self.peak, self.live)
        try:
            return await super().transfer(creds, carrier_call_id, xml_url)
        finally:
            self.live -= 1


@pytest.fixture
def labels(monkeypatch, alerts) -> list[str | None]:
    committed: list[str | None] = []

    async def commit_next_action(db: Any, *, action: dict[str, Any] | None, **row: Any) -> None:
        committed.append(action["label"] if action else None)

    monkeypatch.setattr(session_module, "commit_next_action", commit_next_action)
    return committed


async def test_escalation_during_a_plain_transfer_bridges_to_the_urgent_target(alerts, labels):
    carrier = OneAtATime(delay_s=0.5)
    results: dict[str, dict[str, Any]] = {}

    async def both(driven: Driven) -> None:
        session = driven.session

        async def plain() -> None:
            results["plain"] = await session.transfer("Front desk")

        async def urgent() -> None:
            await asyncio.sleep(0.2)
            results["urgent"] = await session.escalate("chest pain", None, "tool")

        session.spawn(plain())
        session.spawn(urgent())

    driven = await drive_session(
        BOTH, FakeScript(), until_closed, on_connected=both, deps=session_deps(adapter=carrier)
    )
    await driven.session.hang_up()
    assert results == {"plain": {"status": "escalating"}, "urgent": {"status": "escalated"}}
    assert (labels, carrier.peak, len(carrier.transfers)) == (["Front desk", "Urgent"], 1, 1)
    assert [event["outcome"] for event in events(driven, "transfer")] == ["superseded", "connected"]
    assert [payload["outcome"] for payload in escalation(alerts)] == ["connected"]
    assert (driven.ends, carrier.hangups) == (["escalated"], [])
    assert spoken(driven)[-1] == TEXTS["escalation_handoff"].text


async def test_transfer_during_an_escalation_is_unavailable(alerts, labels):
    carrier = OneAtATime(delay_s=0.5)
    results: dict[str, dict[str, Any]] = {}

    async def both(driven: Driven) -> None:
        session = driven.session

        async def urgent() -> None:
            results["urgent"] = await session.escalate("chest pain", None, "tool")

        async def plain() -> None:
            await asyncio.sleep(0.2)
            results["plain"] = await session.transfer("Front desk")

        session.spawn(urgent())
        session.spawn(plain())

    driven = await drive_session(
        BOTH, FakeScript(), until_closed, on_connected=both, deps=session_deps(adapter=carrier)
    )
    assert results == {"plain": {"status": "unavailable"}, "urgent": {"status": "escalated"}}
    assert (labels, carrier.peak, len(carrier.transfers)) == (["Urgent"], 1, 1)
    assert driven.ends == ["escalated"]


async def test_an_alert_that_raises_never_stops_the_transfer(alerts, monkeypatch):
    async def write_event_now(db: Any, **fields: Any) -> None:
        raise RuntimeError("alert broke")

    monkeypatch.setattr(session_module, "write_event_now", write_event_now)
    carrier = Carrier()
    script = FakeScript(transcripts=["seene mein dard hai"], replies=[REASON])
    driven = await drive_session(PLAN, script, ask, deps=session_deps(adapter=carrier))
    assert len(carrier.transfers) == 1 and driven.ends == ["escalated"]
    assert spoken(driven)[-1] == TEXTS["escalation_handoff"].text
    [log] = logged(driven, "escalation_alert_failed")
    assert (log["error"], log["log_level"]) == ("RuntimeError('alert broke')", "error")
    assert events(driven, "escalation_alert_failed") == [
        {"error": "RuntimeError('alert broke')", "outcome": "connected"}
    ]


async def test_a_failed_escalation_transfer_interrupts_the_answer_for_the_alerted_line(alerts):
    carrier = Carrier(fail=PlivoApiError(503, "unavailable"))
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji " * 150)])

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("haan_bataiye"))
        await until(driven, lambda: bool(driven.media.events("playAudio")))
        await driven.session.escalate(None, "behosh", "phrase")
        await until_closed(driven)

    driven = await drive_session(PLAN, script, caller, deps=session_deps(adapter=carrier))
    assert driven.ends == ["escalated"] and spoken(driven)[-1] == TEXTS["escalation_alerted"].text


async def test_an_escalation_that_connects_after_the_call_ended_never_hangs_up_the_bridge(alerts):
    carrier = Carrier(delay_s=1.0)
    results: list[dict[str, Any]] = []

    async def caller(driven: Driven) -> None:
        session = driven.session
        await driven.media.send_silence(0.3)
        escalating = asyncio.ensure_future(session.escalate(None, "behosh", "phrase"))
        await driven.media.send_silence(0.2)
        await session.close("max_duration", None)
        await until_closed(driven)
        results.append(await escalating)

    driven = await drive_session(PLAN, FakeScript(), caller, deps=session_deps(adapter=carrier))
    await driven.session.hang_up()
    assert results == [{"status": "escalated"}] and driven.session.transferred
    assert (carrier.hangups, len(carrier.transfers), driven.ends) == ([], 1, ["max_duration"])
    assert [payload["outcome"] for payload in escalation(alerts)] == ["connected"]


async def test_an_escalation_without_an_urgent_target_alerts_and_closes(alerts):
    agent = compile_inputs().agent.model_dump(mode="json") | {
        "escalation": {"enabled": True, "warm_transfer": True},
        "transfer": {"targets": [URGENT | {"urgent": False}]},
    }
    plan = compile_call(compile_inputs(agent=AgentConfig.model_validate(agent)))
    carrier = Carrier()
    results: list[dict[str, Any]] = []

    async def escalate(driven: Driven) -> None:
        results.append(await driven.session.escalate(None, "behosh", "phrase"))

    driven = await drive_session(
        plan, FakeScript(), until_closed, on_connected=escalate, deps=session_deps(adapter=carrier)
    )
    assert results == [{"status": "escalated"}] and carrier.transfers == []
    assert escalation(alerts) == [
        {"source": "phrase", "reason": None, "phrase": "behosh", "target": None, "outcome": "failed"}
    ]
    assert driven.ends == ["escalated"] and spoken(driven)[-1] == TEXTS["escalation_alerted"].text
