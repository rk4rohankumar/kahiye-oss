import asyncio
from typing import Any

import pytest
from call_driver import Driven, clip, drive_session, events, logged, session_deps, spoken, until, until_closed
from compile_fixtures import compile_inputs
from pipecat_strict import PIPECAT_STRICT

import kahiye.engine.session as session_module
from kahiye.audio import SpeechError
from kahiye.compiler import compile_call
from kahiye.contracts import CompiledCall
from kahiye.engine.fakes import FakeScript, FakeTurn

pytestmark = PIPECAT_STRICT
COMPILED = compile_call(compile_inputs())
REPLY = "ji, boliye."


class SlowSpeech:
    def __init__(self, delay_s: float) -> None:
        self.delay_s = delay_s

    async def synthesise(self, text: str, locale: str, voice: Any) -> bytes:
        await asyncio.sleep(self.delay_s)
        return b"\xff" * 4000


@pytest.fixture(autouse=True)
def no_prerender(monkeypatch) -> None:
    async def defer_prerender(jobs: Any, tenant_id: Any) -> None:
        pass

    monkeypatch.setattr(session_module, "defer_prerender", defer_prerender)


@pytest.fixture(autouse=True)
def discarded(monkeypatch) -> list[Any]:
    calls: list[Any] = []

    async def mark_recording_discarded(db: Any, *, tenant_id: Any, call_id: Any) -> None:
        calls.append(call_id)

    monkeypatch.setattr(session_module, "mark_recording_discarded", mark_recording_discarded)
    return calls


def without_greeting(compiled: CompiledCall) -> CompiledCall:
    texts = compiled.fixed_texts["hi-IN"]
    texts = texts | {"greeting": texts["greeting"].model_copy(update={"text": "", "audio_key": None})}
    return compiled.model_copy(update={"fixed_texts": {"hi-IN": texts}})


async def test_a_dropped_hello_is_answered_after_the_disclosure_when_there_is_no_greeting():
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn(REPLY)])

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.2)
        await driven.media.send_audio(clip("haan_bataiye"))
        await until(driven, lambda: bool(events(driven, "disclosure_played")))
        await driven.media.send_silence(3.0)
        await driven.media.disconnect()

    deps = session_deps(speech=SlowSpeech(3.0))
    driven = await drive_session(without_greeting(COMPILED), script, caller, deps=deps, opener=True)
    disclosure = COMPILED.fixed_texts["hi-IN"]["disclosure"].text
    assert events(driven, "opener_gate_dropped") == [{"count": 1}]
    assert spoken(driven) == [disclosure, REPLY] and len(script.requests) == 1


async def test_an_opener_failure_after_the_disclosure_still_opens_the_gate():
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn(REPLY)])

    async def broken(driven: Driven) -> None:
        async def speak(text: str) -> None:
            raise RuntimeError("greeting broke")

        driven.handle.speak = speak  # type: ignore[method-assign]

    async def caller(driven: Driven) -> None:
        await until(driven, lambda: bool(events(driven, "disclosure_played")))
        await driven.media.send_silence(0.5)
        await driven.media.send_audio(clip("haan_bataiye"))
        await driven.media.send_silence(3.0)
        await driven.media.disconnect()

    driven = await drive_session(
        COMPILED, script, caller, on_connected=broken, deps=session_deps(speech=SlowSpeech(0.0)), opener=True
    )
    assert not driven.handle.gate.armed and len(script.requests) == 1 and REPLY in spoken(driven)
    assert events(driven, "opener_failed") == [{"error": "RuntimeError('greeting broke')"}]
    assert not driven.handle.discarded and driven.ends == ["callee_hangup"]
    [log] = logged(driven, "opener_failed")
    assert log["log_level"] == "error"


async def test_an_opener_failure_before_the_disclosure_ends_degraded_and_discards_the_recording(discarded):
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn(REPLY)])

    async def broken(driven: Driven) -> None:
        initialize = driven.handle.initialize_flow

        async def initialize_then_fail() -> None:
            await initialize()
            raise RuntimeError("flow broke")

        driven.handle.initialize_flow = initialize_then_fail  # type: ignore[method-assign]

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.5)
        await driven.media.send_audio(clip("haan_bataiye"))
        await until_closed(driven)

    driven = await drive_session(
        COMPILED, script, caller, on_connected=broken, deps=session_deps(speech=SlowSpeech(0.0)), opener=True
    )
    texts = COMPILED.fixed_texts["hi-IN"]
    assert driven.ends == ["provider_error"] and script.requests == []
    assert driven.handle.discarded and driven.handle.recording is None and not driven.handle.gate.armed
    assert events(driven, "disclosure_played") == [] and spoken(driven) == [
        texts["apology"].text,
        texts["closing"].text,
    ]
    assert events(driven, "opener_failed") == [{"error": "RuntimeError('flow broke')"}]
    assert discarded == [driven.session.call.call_id] and not logged(driven, "session_task_failed")


class BrokenSpeech:
    async def synthesise(self, text: str, locale: str, voice: Any) -> bytes:
        raise SpeechError("tts down")


async def test_a_disclosure_synthesis_failure_cancels_and_discards_the_recording(discarded):
    driven = await drive_session(
        COMPILED, FakeScript(), until_closed, deps=session_deps(speech=BrokenSpeech()), opener=True
    )
    assert driven.ends == ["provider_error"] and driven.handle.discarded and driven.handle.recording is None
    assert discarded == [driven.session.call.call_id]
