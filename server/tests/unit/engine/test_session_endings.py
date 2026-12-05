import asyncio
from typing import Any

from call_driver import (
    HMAC_KEY,
    SETTINGS,
    Driven,
    clip,
    drive_session,
    events,
    logged,
    session_deps,
    spoken,
    until,
    until_closed,
    with_limits,
)
from compile_fixtures import compile_inputs
from pipecat.frames.frames import Frame, InterruptionFrame
from pipecat_strict import PIPECAT_STRICT

import kahiye.engine.session as session_module
from kahiye.compiler import compile_call
from kahiye.core.phone import phone_hmac
from kahiye.engine.fakes import FakeScript, FakeTurn

pytestmark = PIPECAT_STRICT
COMPILED = compile_call(compile_inputs())
TEXTS = COMPILED.fixed_texts["hi-IN"]
END = FakeTurn(tool=("end_call", {"reason": "goals_met"}))


async def speak(driven: Driven, name: str = "theek_hai") -> None:
    await driven.media.send_silence(0.3)
    await driven.media.send_audio(clip(name))


async def test_probe_after_silence_probe_s_and_reset_on_speech():
    script = FakeScript(transcripts=["haan bataiye", "theek hai"], replies=[FakeTurn("ji."), FakeTurn("achha.")])

    async def caller(driven: Driven) -> None:
        await speak(driven, "haan_bataiye")
        await until(driven, lambda: len(events(driven, "silence_probe")) == 1)
        await speak(driven)
        await until_closed(driven)

    driven = await drive_session(with_limits(COMPILED, silence_probe_s=1, max_probes=2), script, caller)
    assert events(driven, "silence_probe") == [{"n": 1}, {"n": 1}, {"n": 2}]
    assert spoken(driven)[-1] == TEXTS["farewell"].text and driven.ends == ["silence"]


async def test_watchdog_and_tool_pending_suppress_the_probe():
    release = asyncio.Event()
    script = FakeScript(transcripts=["mujhe aage se calls nahi chahiye"], replies=[FakeTurn(tool=("opt_out", {}))])

    async def caller(driven: Driven) -> None:
        session = driven.session

        async def slow_opt_out(source: str) -> dict:
            await release.wait()
            return {"status": "unavailable"}

        session.opt_out = slow_opt_out
        await speak(driven, "haan_bataiye")
        await until(driven, lambda: driven.handle.tool_pending)
        await session.on_user_idle()
        release.set()
        await until(driven, lambda: not driven.handle.tool_pending)
        driven.handle.watchdog._member = object()
        await session.on_user_idle()
        driven.handle.watchdog._member = None
        await session.on_user_idle()
        await driven.media.disconnect()

    driven = await drive_session(COMPILED, script, caller)
    assert events(driven, "silence_probe") == [{"n": 1}]


async def test_escalate_preempts_an_ending_that_has_not_closed():
    results: list[bool] = []
    script = FakeScript(transcripts=["theek hai"], replies=[END])

    async def caller(driven: Driven) -> None:
        session = driven.session
        await speak(driven)
        await until(driven, lambda: session.reason == "goals_met")
        results.append(await session.close("escalated", None, preempt=True))
        await until_closed(driven)
        results.append(await session.close("escalated", None, preempt=True))

    driven = await drive_session(COMPILED, script, caller)
    assert results == [True, False] and driven.ends == ["escalated"]


async def test_second_ending_is_ignored():
    results: list[bool] = []
    script = FakeScript(transcripts=["theek hai"], replies=[END])

    async def caller(driven: Driven) -> None:
        await speak(driven)
        await until(driven, lambda: driven.session.reason == "goals_met")
        results.append(await driven.session.close("max_duration", "farewell"))
        await until_closed(driven)

    driven = await drive_session(COMPILED, script, caller)
    assert results == [False] and driven.ends == ["goals_met"]
    assert spoken(driven).count(TEXTS["farewell"].text) == 1


async def test_degrade_during_a_farewell_appends_nothing():
    script = FakeScript(transcripts=["theek hai"], replies=[END])

    async def caller(driven: Driven) -> None:
        await speak(driven)
        await until(driven, lambda: driven.session.reason == "goals_met")
        await driven.session.degrade("tts lost")
        await until_closed(driven)

    driven = await drive_session(COMPILED, script, caller)
    assert driven.ends == ["goals_met"] and events(driven, "error") == []
    assert not {TEXTS["apology"].text, TEXTS["closing"].text} & set(spoken(driven))


async def test_degrade_interrupts_before_it_mutes_the_caller():
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji " * 150)])

    async def caller(driven: Driven) -> None:
        queue_frame = driven.handle.worker.queue_frame

        async def behind_caller_audio(frame: Frame) -> None:
            if isinstance(frame, InterruptionFrame):
                await driven.media.send_silence(0.2)
            await queue_frame(frame)

        driven.handle.worker.queue_frame = behind_caller_audio  # type: ignore[method-assign]
        await speak(driven, "haan_bataiye")
        await until(driven, lambda: bool(driven.media.events("playAudio")))
        await driven.session.degrade("stt lost")
        assert driven.handle.injector.interrupted.is_set()
        await until_closed(driven)

    driven = await drive_session(COMPILED, script, caller)
    assert driven.ends == ["provider_error"]
    assert spoken(driven)[-2:] == [TEXTS["apology"].text, TEXTS["closing"].text]


async def test_degrade_failure_still_schedules_the_cancel():
    async def broken(driven: Driven) -> None:
        async def fail() -> None:
            raise RuntimeError("interrupt failed")

        driven.handle.interrupt_bot = fail
        try:
            await driven.session.degrade("stt lost")
        except RuntimeError:
            pass

    driven = await drive_session(COMPILED, FakeScript(), until_closed, on_connected=broken)
    assert driven.ends == ["provider_error"] and logged(driven, "call_cancel")


async def test_session_task_exceptions_are_logged():
    async def crash() -> None:
        raise RuntimeError("boom")

    async def caller(driven: Driven) -> None:
        driven.session.spawn(crash())
        await driven.media.send_silence(0.3)
        await driven.media.disconnect()

    driven = await drive_session(COMPILED, FakeScript(), caller)
    [log] = logged(driven, "session_task_failed")
    assert log["error"] == "RuntimeError('boom')" and log["log_level"] == "error"


async def test_opt_out_is_idempotent(monkeypatch):
    writes: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []

    async def write_dnc(db: Any, **row: Any) -> None:
        writes.append(row)

    monkeypatch.setattr(session_module, "write_dnc", write_dnc)

    async def twice(driven: Driven) -> None:
        results.extend([await driven.session.opt_out("phrase"), await driven.session.opt_out("tool")])

    driven = await drive_session(COMPILED, FakeScript(), until_closed, on_connected=twice)
    assert results == [{"status": "opted_out"}, {"status": "opted_out"}]
    assert writes == [
        {
            "tenant_id": driven.session.call.tenant_id,
            "phone_hmac": phone_hmac(HMAC_KEY, "+919000000002"),
            "call_id": driven.session.call.call_id,
            "source": "in_call_phrase",
        }
    ]
    assert events(driven, "opt_out") == [{"source": "phrase"}] and driven.ends == ["opt_out"]
    assert spoken(driven).count(TEXTS["opt_out_confirmation"].text) == 1


async def closed_or_hang_up(driven: Driven, seconds: float = 8.0) -> None:
    deadline = asyncio.get_running_loop().time() + seconds
    while not driven.media.closed.is_set() and asyncio.get_running_loop().time() < deadline:
        await driven.media.send_silence(0.2)
    if not driven.media.closed.is_set():
        await driven.media.disconnect()


async def test_a_failed_wrap_up_still_ends_at_max_duration():
    async def broken(driven: Driven) -> None:
        async def note(kind: str, text: str) -> None:
            raise RuntimeError("note failed")

        driven.handle.note = note  # type: ignore[method-assign]

    plan = with_limits(COMPILED, wrap_up_before_end_s=1, max_duration_s=2)
    driven = await drive_session(plan, FakeScript(), closed_or_hang_up, on_connected=broken)
    assert driven.ends == ["max_duration"] and events(driven, "wrap_up") == [{}]
    [log] = logged(driven, "wrap_up_failed")
    assert log["error"] == "RuntimeError('note failed')" and log["log_level"] == "error"


async def test_a_failed_farewell_still_schedules_the_cancel(monkeypatch):
    monkeypatch.setattr(session_module, "FAREWELL_DRAIN_S", 1.0)

    async def broken(driven: Driven) -> None:
        async def set_node_from_config(node: Any) -> None:
            raise RuntimeError("node failed")

        driven.handle.flow.set_node_from_config = set_node_from_config  # type: ignore[method-assign]
        try:
            await driven.session.close("max_duration", "farewell")
        except RuntimeError:
            pass

    driven = await drive_session(COMPILED, FakeScript(), closed_or_hang_up, on_connected=broken)
    assert driven.ends == ["max_duration"] and logged(driven, "call_cancel")


async def test_opt_out_without_an_hmac_key_logs_the_skipped_dnc_write(monkeypatch):
    writes: list[dict[str, Any]] = []

    async def write_dnc(db: Any, **row: Any) -> None:
        writes.append(row)

    monkeypatch.setattr(session_module, "write_dnc", write_dnc)

    async def opt_out(driven: Driven) -> None:
        await driven.session.opt_out("phrase")

    deps = session_deps(settings=SETTINGS.model_copy(update={"phone_hmac_key": None}))
    driven = await drive_session(COMPILED, FakeScript(), until_closed, on_connected=opt_out, deps=deps)
    assert writes == [] and driven.ends == ["opt_out"]
    assert events(driven, "dnc_skipped") == [{"reason": "phone_hmac_key_missing"}]
    [log] = logged(driven, "dnc_skipped")
    assert (log["reason"], log["log_level"]) == ("phone_hmac_key_missing", "error")


async def test_decline_during_an_ending_discards_without_speaking(monkeypatch):
    declined: list[Any] = []
    results: list[dict[str, Any]] = []

    async def mark_recording_declined(db: Any, **row: Any) -> None:
        declined.append(row["call_id"])

    monkeypatch.setattr(session_module, "mark_recording_declined", mark_recording_declined)
    script = FakeScript(transcripts=["theek hai"], replies=[END])

    said: list[str] = []

    async def caller(driven: Driven) -> None:
        say = driven.session.say

        async def recorded(key: Any, *, interruptible: bool) -> float:
            said.append(key)
            return await say(key, interruptible=interruptible)

        driven.session.say = recorded
        await speak(driven)
        await until(driven, lambda: driven.session.closing)
        results.append(await driven.session.decline_recording("phrase"))
        await until_closed(driven)

    driven = await drive_session(COMPILED, script, caller)
    assert results == [{"status": "recording_declined"}] and declined == [driven.session.call.call_id]
    assert driven.handle.discarded and events(driven, "recording_declined") == [{"source": "phrase"}]
    assert said == [] and driven.ends == ["goals_met"]


async def test_a_failed_dnc_write_is_recorded_and_retried_once_at_finish(monkeypatch):
    attempts: list[dict[str, Any]] = []

    async def write_dnc(db: Any, **row: Any) -> None:
        attempts.append(row)
        if len(attempts) == 1:
            raise OSError("db down")

    async def flush(*args: Any, **kwargs: Any) -> bool:
        return True

    async def finish_call(*args: Any, **kwargs: Any) -> None:
        pass

    monkeypatch.setattr(session_module, "write_dnc", write_dnc)
    monkeypatch.setattr(session_module, "flush", flush)
    monkeypatch.setattr(session_module, "finish_call", finish_call)

    async def opt_out(driven: Driven) -> None:
        await driven.session.opt_out("phrase")

    driven = await drive_session(COMPILED, FakeScript(), until_closed, on_connected=opt_out)
    assert len(attempts) == 1 and driven.ends == ["opt_out"]
    assert events(driven, "dnc_write_failed") == [{"error": "OSError('db down')"}]
    await driven.session.finish({}, {})
    assert len(attempts) == 2 and attempts[1] == attempts[0]
    await driven.session.finish({}, {})
    assert len(attempts) == 2
