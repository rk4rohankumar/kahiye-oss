from call_driver import Driven, clip, drive
from compile_fixtures import compile_inputs, profile
from pipecat_strict import PIPECAT_STRICT

from kahiye.compiler import compile_call
from kahiye.contracts import CompiledCall, TurnProfile
from kahiye.engine.fakes import FakeScript, FakeTurn

pytestmark = PIPECAT_STRICT
EAGER_STOP = {"type": "eager_external", "timeout_s": 0.2, "speculation_timeout_s": 2.0}


def eager_call(*, watchdog_s: float | None = None) -> CompiledCall:
    config = profile("pstn_c").model_dump(by_alias=True, exclude_none=True)
    config["user_turn_strategies"]["stop"] = [EAGER_STOP]
    compiled = compile_call(compile_inputs(turn_profile=TurnProfile.model_validate(config)))
    if watchdog_s is None:
        return compiled
    llm = compiled.providers.llm.model_copy(update={"ttft_watchdog_s": watchdog_s})
    return compiled.model_copy(update={"providers": compiled.providers.model_copy(update={"llm": llm})})


def spoken(driven: Driven) -> list[str]:
    return [turn.spoken_text for turn in driven.record.turns if turn.role == "assistant"]


def last_user_message(script: FakeScript, index: int) -> str:
    return [message["content"] for message in script.requests[index].messages if message["role"] == "user"][-1]


async def say_then_wait(driven: Driven, *names: str, gap_s: float = 0.6) -> None:
    await driven.media.send_silence(0.6)
    for index, name in enumerate(names):
        if index:
            await driven.media.send_silence(gap_s)
        await driven.media.send_audio(clip(name))
    await driven.media.send_silence(2.5)
    await driven.media.disconnect()


async def test_a_matching_eager_transcript_answers_before_the_final():
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji.")], final_delay_s=0.6)
    driven = await drive(eager_call(), script, lambda driven: say_then_wait(driven, "haan_bataiye"))
    [request], [final] = script.requests, script.finals
    assert request.at < final
    assert last_user_message(script, 0) == "haan bataiye"
    assert spoken(driven) == ["ji."]


async def test_a_differing_final_discards_the_speculative_answer():
    script = FakeScript(
        transcripts=["haan bataiye"],
        replies=[FakeTurn("pehla jawab."), FakeTurn("doosra jawab.")],
        final_delay_s=0.6,
        revisions={"haan bataiye": "haan bataiye ji"},
    )
    driven = await drive(eager_call(), script, lambda driven: say_then_wait(driven, "haan_bataiye"))
    [final] = script.finals
    assert [request.at < final for request in script.requests] == [True, False]
    assert last_user_message(script, 1) == "haan bataiye ji"
    assert spoken(driven) == ["doosra jawab."]


async def test_resumed_speech_withdraws_the_speculation():
    script = FakeScript(
        transcripts=["haan bataiye", "ruko ek minat"],
        replies=[FakeTurn("pehla jawab.", delay_s=0.4), FakeTurn("ji.")],
        final_delay_s=1.0,
    )
    driven = await drive(
        eager_call(), script, lambda driven: say_then_wait(driven, "haan_bataiye", "ruko_ruko", gap_s=0.55)
    )
    assert len(script.requests) == 2
    assert spoken(driven) == ["ji."]


async def test_a_withdrawn_speculation_disarms_the_watchdog():
    script = FakeScript(
        transcripts=["haan bataiye", "ruko ek minat"],
        replies=[FakeTurn("pehla jawab.", delay_s=3.0), FakeTurn("ji.")],
        final_delay_s=1.0,
    )
    pending: list[bool] = []

    async def caller(driven: Driven) -> None:
        ruko = clip("ruko_ruko")
        await driven.media.send_silence(0.6)
        await driven.media.send_audio(clip("haan_bataiye"))
        await driven.media.send_silence(0.55)
        await driven.media.send_audio(ruko[:6400])
        pending.append(driven.handle.watchdog.pending)
        await driven.media.send_audio(ruko[6400:])
        await driven.media.send_silence(2.5)
        await driven.media.disconnect()

    driven = await drive(eager_call(watchdog_s=1.0), script, caller)
    assert (len(script.requests), pending) == (2, [False])
    assert [event.type for event in driven.record.events if event.type == "ttft_fallback"] == []
    assert script.fallback_requests == []
    assert spoken(driven) == ["ji."]


async def test_a_held_speculation_starts_the_watchdog_at_the_confirmed_turn():
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji.")], final_delay_s=1.5)
    driven = await drive(eager_call(watchdog_s=1.0), script, lambda driven: say_then_wait(driven, "haan_bataiye"))
    [request], [final] = script.requests, script.finals
    assert final - request.at > 1.0
    assert [event.type for event in driven.record.events if event.type == "ttft_fallback"] == []
    assert spoken(driven) == ["ji."]
