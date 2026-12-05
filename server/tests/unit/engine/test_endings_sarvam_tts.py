from typing import Any

from call_driver import (
    Carrier,
    Driven,
    clip,
    drive_session,
    events,
    logged,
    session_deps,
    until,
    until_closed,
    with_limits,
)
from compile_fixtures import bilingual_inputs, compile_inputs, flow_agent
from pipecat_strict import PIPECAT_STRICT
from test_end_call_sarvam_tts import SarvamTTSProviders, bulbul
from test_escalate_session import PLAN as ESCALATION
from test_escalate_session import alerts, escalation_plan
from test_transfer_session import PLAN as TRANSFER

import kahiye.engine.session as session_module
from kahiye.compiler import compile_call, load_platform_texts
from kahiye.contracts import CompiledCall, FixedTextKey, Locale
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.telephony.plivo.applications import PlivoApiError

pytestmark = PIPECAT_STRICT
__all__ = ["alerts"]
ESCALATE = FakeTurn(tool=("escalate", {"reason": "chest pain"}))
COMPILED = compile_call(compile_inputs())
BILINGUAL = compile_call(bilingual_inputs())


def text(compiled: CompiledCall, key: FixedTextKey, locale: Locale = "hi-IN") -> str:
    return compiled.fixed_texts[locale][key].text


async def speak_then_wait(driven: Driven) -> None:
    await driven.media.send_silence(0.3)
    await driven.media.send_audio(clip("theek_hai"))
    await until_closed(driven)


async def run(compiled: CompiledCall, script: FakeScript, caller=speak_then_wait, **kwargs) -> tuple[Driven, list[str]]:
    texts: list[str] = []
    async with bulbul(texts) as url:
        driven = await drive_session(compiled, script, caller, providers=SarvamTTSProviders(script, url), **kwargs)
    return driven, texts


def finished(driven: Driven) -> bool:
    return driven.media.closed.is_set() and not logged(driven, "pipeline_hard_cancelled")


async def test_end_call_farewell_in_the_current_locale_finishes():
    async def english(driven: Driven) -> None:
        driven.session.language = "en-IN"

    script = FakeScript(
        transcripts=["theek hai"], replies=[FakeTurn("okay.", tool=("end_call", {"reason": "goals_met"}))]
    )
    driven, texts = await run(BILINGUAL, script, on_connected=english)
    assert texts == ["okay.", text(BILINGUAL, "farewell", "en-IN")]
    assert driven.ends == ["goals_met"] and finished(driven)


async def test_silence_after_the_last_probe_ends_with_the_farewell():
    script = FakeScript(transcripts=["theek hai"], replies=[FakeTurn("ji.")])
    driven, texts = await run(with_limits(COMPILED, silence_probe_s=1, max_probes=1), script)
    assert texts == ["ji.", text(COMPILED, "silence_probe"), text(COMPILED, "farewell")]
    assert events(driven, "silence_probe") == [{"n": 1}]
    assert driven.ends == ["silence"] and finished(driven)


async def test_max_duration_says_wrap_up_then_farewell():
    driven, texts = await run(
        with_limits(COMPILED, wrap_up_before_end_s=2, max_duration_s=3), FakeScript(), caller=until_closed
    )
    assert texts == [text(COMPILED, "wrap_up"), text(COMPILED, "farewell")]
    assert events(driven, "wrap_up") == [{}]
    assert events(driven, "platform_note") == [{"kind": "wrap_up", "text": load_platform_texts().wrap_up_note}]
    assert driven.ends == ["max_duration"] and finished(driven)


async def test_opt_out_ends_with_the_confirmation_on_the_real_sarvam_tts(monkeypatch):
    writes: list[dict[str, Any]] = []

    async def write_dnc(db: Any, **row: Any) -> None:
        writes.append(row)

    monkeypatch.setattr(session_module, "write_dnc", write_dnc)
    script = FakeScript(transcripts=["mujhe aage se calls nahi chahiye"], replies=[FakeTurn(tool=("opt_out", {}))])
    driven, texts = await run(COMPILED, script)
    assert texts == [text(COMPILED, "opt_out_confirmation")]
    assert [row["source"] for row in writes] == ["in_call_tool"]
    assert events(driven, "opt_out") == [{"source": "tool"}]
    assert driven.ends == ["opt_out"] and finished(driven)


async def test_transfer_on_the_real_sarvam_tts_finishes(monkeypatch):
    async def commit_next_action(db: Any, **row: Any) -> None:
        pass

    monkeypatch.setattr(session_module, "commit_next_action", commit_next_action)
    carrier = Carrier()
    turn = FakeTurn(tool=("transfer_to_human", {"target": "Front desk"}))
    script = FakeScript(transcripts=["kisi insaan se baat karni hai"], replies=[turn])
    driven, texts = await run(TRANSFER, script, deps=session_deps(adapter=carrier))
    assert texts == [text(TRANSFER, "transfer_line")] and len(carrier.transfers) == 1
    assert driven.ends == ["transfer"] and finished(driven) and carrier.stops == []


async def test_escalate_with_transfer_on_the_real_sarvam_tts_finishes(alerts):
    carrier = Carrier()
    script = FakeScript(
        transcripts=["seene mein dard hai"], replies=[FakeTurn(tool=("escalate", {"reason": "chest pain"}))]
    )
    driven, texts = await run(ESCALATION, script, deps=session_deps(adapter=carrier))
    assert texts == [text(ESCALATION, "escalation_handoff")] and len(carrier.transfers) == 1
    assert driven.ends == ["escalated"] and finished(driven)


async def test_escalation_failed_line_then_end_on_the_real_sarvam_tts(alerts):
    carrier = Carrier(fail=PlivoApiError(503, "unavailable"))
    script = FakeScript(
        transcripts=["seene mein dard hai"], replies=[FakeTurn(tool=("escalate", {"reason": "chest pain"}))]
    )
    driven, texts = await run(ESCALATION, script, deps=session_deps(adapter=carrier))
    assert texts == [text(ESCALATION, "escalation_alerted")] and carrier.transfers == []
    assert driven.ends == ["escalated"] and finished(driven)


async def test_escalate_preempting_a_farewell_on_the_real_sarvam_tts_transfers_and_finishes(alerts):
    carrier = Carrier()
    script = FakeScript(transcripts=["theek hai"], replies=[FakeTurn(tool=("end_call", {"reason": "goals_met"}))])

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("theek_hai"))
        await until(driven, lambda: driven.session.reason == "goals_met")
        await driven.session.escalate(None, "behosh", "phrase")
        await until_closed(driven)

    driven, texts = await run(ESCALATION, script, caller, deps=session_deps(adapter=carrier))
    assert len(carrier.transfers) == 1 and texts == [text(ESCALATION, "farewell")]
    assert driven.ends == ["escalated"] and finished(driven)


async def test_phrase_escalation_mid_answer_on_the_real_sarvam_tts_finishes(alerts):
    carrier = Carrier()
    long = "pehli baat yeh hai. doosri baat yeh hai. teesri baat yeh hai. chauthi baat yeh hai."
    script = FakeScript(
        transcripts=["haan bataiye", "jaldi ambulance bulao"], replies=[FakeTurn(long), FakeTurn("ji.")]
    )

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("haan_bataiye"))
        await until(driven, lambda: bool(driven.media.events("playAudio")))
        await driven.media.send_audio(clip("ruko_ruko"))
        await until_closed(driven)

    driven, texts = await run(ESCALATION, script, caller, deps=session_deps(adapter=carrier))
    assert events(driven, "phrase_detected") == [{"set": "escalation", "phrase": "ambulance"}]
    assert len(carrier.transfers) == 1 and texts[-1] == text(ESCALATION, "escalation_handoff")
    assert driven.ends == ["escalated"] and finished(driven)


async def test_escalate_without_warm_transfer_on_the_real_sarvam_tts_finishes(alerts):
    carrier = Carrier()
    plan = escalation_plan(warm_transfer=False)
    script = FakeScript(transcripts=["seene mein dard hai"], replies=[ESCALATE])
    driven, texts = await run(plan, script, deps=session_deps(adapter=carrier))
    assert texts == [] and len(carrier.transfers) == 1
    assert driven.ends == ["escalated"] and finished(driven)


async def test_take_message_end_on_the_real_sarvam_tts_finishes():
    plan = compile_call(compile_inputs(agent=flow_agent()))
    script = FakeScript(
        transcripts=["sandesh chhodna hai", "Ravi, kal call kijiye"],
        replies=[
            FakeTurn(tool=("go_leave_message", {})),
            FakeTurn("aapka naam kya hai?"),
            FakeTurn(tool=("save_answers", {"caller_name": "Ravi", "text": "kal call kijiye"})),
            FakeTurn("theek hai.", tool=("end_call", {"reason": "goals_met"})),
        ],
    )

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("haan_bataiye"))
        await until(driven, lambda: len(script.requests) >= 2)
        await driven.media.send_silence(1.5)
        await driven.media.send_audio(clip("theek_hai"))
        await until_closed(driven)

    driven, texts = await run(plan, script, caller)
    assert texts == ["aapka naam kya hai?", "theek hai.", text(plan, "farewell")]
    assert driven.ends == ["message_taken"] and finished(driven)
