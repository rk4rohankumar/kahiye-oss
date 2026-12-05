import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from call_driver import (
    SETTINGS,
    Carrier,
    Driven,
    clip,
    drive_session,
    events,
    logged,
    session_deps,
    spoken,
    until_closed,
)
from compile_fixtures import compile_inputs
from pipecat_strict import PIPECAT_STRICT

import kahiye.engine.session as session_module
from kahiye.compiler import compile_call
from kahiye.contracts import AgentConfig
from kahiye.core.tokens import verify_token
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.telephony.plivo.applications import PlivoApiError

pytestmark = PIPECAT_STRICT
TARGETS = {"targets": [{"label": "Front desk", "e164": "+919000000005", "hours": "24x7"}]}
AGENT = compile_inputs().agent.model_dump(mode="json") | {
    "transfer": TARGETS,
    "tools": {"builtins": {"transfer_to_human": True}},
}
PLAN = compile_call(compile_inputs(agent=AgentConfig.model_validate(AGENT)))
TEXTS = PLAN.fixed_texts["hi-IN"]


@pytest.fixture
def actions(monkeypatch) -> list[dict[str, Any]]:
    committed: list[dict[str, Any]] = []

    async def commit_next_action(db: Any, **row: Any) -> None:
        committed.append(row)

    monkeypatch.setattr(session_module, "commit_next_action", commit_next_action)
    return committed


def script(*replies: FakeTurn) -> FakeScript:
    return FakeScript(transcripts=["kisi insaan se baat karni hai", "theek hai"], replies=list(replies))


async def eventually(done: Callable[[], bool], seconds: float = 5.0) -> None:
    for _ in range(int(seconds / 0.05)):
        if done():
            return
        await asyncio.sleep(0.05)
    raise TimeoutError


async def ask(driven: Driven) -> None:
    await driven.media.send_silence(0.3)
    await driven.media.send_audio(clip("haan_bataiye"))
    await until_closed(driven)


async def test_transfer_closes_the_stream_without_a_rest_hangup(actions):
    carrier = Carrier()
    turn = FakeTurn(tool=("transfer_to_human", {"target": "Front desk"}))
    driven = await drive_session(PLAN, script(turn), ask, deps=session_deps(adapter=carrier))
    await driven.session.hang_up()
    [url] = carrier.transfers
    assert url.startswith("https://voice.example.test/plivo/transfer-xml/")
    claims = verify_token(SETTINGS, url.rsplit("/", 1)[1], purpose="callback", now=0)
    assert (claims.call_id, claims.tenant_id) == (driven.session.call.call_id, driven.session.call.tenant_id)
    assert actions == [
        {
            "tenant_id": driven.session.call.tenant_id,
            "call_id": driven.session.call.call_id,
            "action": {
                "kind": "transfer",
                "label": "Front desk",
                "e164": "+919000000005",
                "caller_id_e164": "+919000000001",
            },
        }
    ]
    assert events(driven, "transfer") == [{"target": "Front desk", "outcome": "connected", "status_code": 202}]
    assert spoken(driven)[-1] == TEXTS["transfer_line"].text
    assert (carrier.hangups, carrier.stops, driven.ends) == ([], [], ["transfer"])
    assert driven.media.closed.is_set() and not logged(driven, "pipeline_hard_cancelled")


async def test_transfer_falls_back_to_stop_stream_after_2_s(actions):
    carrier = Carrier()

    async def stuck(driven: Driven) -> None:
        async def end() -> None:
            pass

        driven.handle.end = end

    turn = FakeTurn(tool=("transfer_to_human", {"target": "Front desk"}))
    driven = await drive_session(PLAN, script(turn), ask, on_connected=stuck, deps=session_deps(adapter=carrier))
    assert carrier.stops == [driven.session.call.carrier_call_id]
    assert events(driven, "stream_stop") == [{"status": "sent"}] and driven.ends == ["transfer"]


async def test_caller_hangup_cancels_a_pending_transfer(actions):
    carrier = Carrier(delay_s=5.0)

    async def hang_up(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("haan_bataiye"))
        while not actions:
            await driven.media.send_silence(0.1)
        await driven.media.send_silence(0.3)
        await driven.media.disconnect()

    turn = FakeTurn(tool=("transfer_to_human", {"target": "Front desk"}))
    driven = await drive_session(PLAN, script(turn), hang_up, deps=session_deps(adapter=carrier))
    assert carrier.transfers == [] and driven.ends == ["callee_hangup"]
    assert events(driven, "transfer") == [{"target": "Front desk", "outcome": "failed", "status_code": None}]
    assert [row["action"] for row in actions][-1] is None


async def test_failed_transfer_returns_unavailable_and_the_call_continues(actions):
    carrier = Carrier(fail=PlivoApiError(500, "internal error"))
    turns = (
        FakeTurn(tool=("transfer_to_human", {"target": "Front desk"})),
        FakeTurn("maaf kijiye, abhi koi uplabdh nahi hai."),
        FakeTurn(tool=("end_call", {"reason": "goals_met"})),
    )
    plan_script = script(*turns)

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("haan_bataiye"))
        while len(plan_script.requests) < 2:
            await driven.media.send_silence(0.2)
        await driven.media.send_silence(2.5)
        await driven.media.send_audio(clip("theek_hai"))
        await until_closed(driven)

    driven = await drive_session(PLAN, plan_script, caller, deps=session_deps(adapter=carrier))
    [result] = [m for m in plan_script.requests[1].messages if m["role"] == "tool"]
    assert result["content"] == '{"status": "unavailable"}'
    assert [row["action"]["kind"] if row["action"] else None for row in actions] == ["transfer", None]
    assert events(driven, "transfer") == [{"target": "Front desk", "outcome": "failed", "status_code": 500}]
    assert "maaf kijiye, abhi koi uplabdh nahi hai." in spoken(driven) and driven.ends == ["goals_met"]


async def test_unknown_target_is_refused(actions):
    results: list[dict[str, Any]] = []

    async def unknown(driven: Driven) -> None:
        results.append(await driven.session.transfer("Billing"))
        await driven.media.disconnect()

    async def wait(driven: Driven) -> None:
        await driven.session.handle.running

    await drive_session(PLAN, FakeScript(), wait, on_connected=unknown)
    assert results == [{"status": "unknown_target"}] and actions == []


async def test_a_barge_in_during_the_transfer_request_still_ends_the_call(actions):
    carrier = Carrier(delay_s=1.5)
    turn = FakeTurn(tool=("transfer_to_human", {"target": "Front desk"}))
    plan_script = script(turn)

    async def barge_in(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("haan_bataiye"))
        while not actions:
            await driven.media.send_silence(0.1)
        await driven.media.send_audio(clip("ruko_ruko"))
        await until_closed(driven)

    driven = await drive_session(PLAN, plan_script, barge_in, deps=session_deps(adapter=carrier))
    assert len(carrier.transfers) == 1 and driven.ends == ["transfer"]
    assert driven.media.closed.is_set() and not logged(driven, "pipeline_hard_cancelled")


async def test_a_transfer_that_connects_after_another_ending_claimed_the_call_still_counts(actions):
    carrier = Carrier(delay_s=0.3)
    results: list[dict[str, Any]] = []

    async def transfer(driven: Driven) -> None:
        async def ending() -> None:
            await asyncio.sleep(0.1)
            await driven.session.close("max_duration", "farewell")

        driven.session.spawn(ending())
        results.append(await driven.session.transfer("Front desk"))

    async def caller(driven: Driven) -> None:
        await until_closed(driven)
        await eventually(lambda: bool(carrier.stops))

    driven = await drive_session(PLAN, FakeScript(), caller, on_connected=transfer, deps=session_deps(adapter=carrier))
    await driven.session.hang_up()
    assert results == [{"status": "transferring"}] and driven.session.transferred
    assert events(driven, "transfer") == [{"target": "Front desk", "outcome": "connected", "status_code": 202}]
    assert (carrier.hangups, carrier.stops, driven.ends) == (
        [],
        [driven.session.call.carrier_call_id],
        ["max_duration"],
    )
    assert TEXTS["transfer_line"].text not in spoken(driven)


async def test_no_transfer_is_requested_once_the_caller_hung_up_during_the_commit(monkeypatch):
    carrier = Carrier()
    committing, release = asyncio.Event(), asyncio.Event()
    committed: list[Any] = []

    async def commit_next_action(db: Any, *, action: Any, **row: Any) -> None:
        committed.append(action)
        if action is not None:
            committing.set()
            await release.wait()

    monkeypatch.setattr(session_module, "commit_next_action", commit_next_action)

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("haan_bataiye"))
        while not committing.is_set():
            await driven.media.send_silence(0.1)
        await driven.media.disconnect()
        await eventually(lambda: driven.session.hung_up)
        release.set()
        await eventually(lambda: bool(events(driven, "transfer")))

    turn = FakeTurn(tool=("transfer_to_human", {"target": "Front desk"}))
    driven = await drive_session(PLAN, script(turn), caller, deps=session_deps(adapter=carrier))
    assert carrier.transfers == [] and driven.ends == ["callee_hangup"]
    assert events(driven, "transfer") == [{"target": "Front desk", "outcome": "failed", "status_code": None}]
    assert committed[-1] is None


async def test_an_opt_out_cancels_an_in_flight_transfer(actions, monkeypatch):
    writes: list[dict[str, Any]] = []

    async def write_dnc(db: Any, **row: Any) -> None:
        writes.append(row)

    monkeypatch.setattr(session_module, "write_dnc", write_dnc)
    carrier = Carrier(delay_s=1.0)
    results: dict[str, dict[str, Any]] = {}

    async def both(driven: Driven) -> None:
        session = driven.session

        async def plain() -> None:
            results["plain"] = await session.transfer("Front desk")

        async def opt_out() -> None:
            await asyncio.sleep(0.2)
            results["opt_out"] = await session.opt_out("phrase")
            results["again"] = await session.transfer("Front desk")

        session.spawn(plain())
        session.spawn(opt_out())

    driven = await drive_session(
        PLAN, FakeScript(), until_closed, on_connected=both, deps=session_deps(adapter=carrier)
    )
    await eventually(lambda: "plain" in results and "again" in results)
    assert results == {
        "plain": {"status": "unavailable"},
        "opt_out": {"status": "opted_out"},
        "again": {"status": "unavailable"},
    }
    assert carrier.transfers == [] and [row["action"] for row in actions][-1] is None
    assert len(writes) == 1 and driven.ends == ["opt_out"]
    assert spoken(driven)[-1] == TEXTS["opt_out_confirmation"].text
