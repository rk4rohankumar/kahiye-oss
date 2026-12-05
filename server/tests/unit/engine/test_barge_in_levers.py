import asyncio
import base64
import struct
import time
from typing import Any

import audioop
from call_driver import Driven, clip, drive
from compile_fixtures import compile_inputs, profile
from pipecat_strict import PIPECAT_STRICT

from kahiye.compiler import compile_call
from kahiye.contracts import CompiledCall, TurnProfile
from kahiye.engine.fakes import WORD_S, FakeScript, FakeTurn

pytestmark = PIPECAT_STRICT
LONG_REPLY = "pehli baat yeh hai. doosri baat yeh hai. teesri baat yeh hai. chauthi baat yeh hai."
DISCLOSURE_TONE = audioop.lin2ulaw(struct.pack("<16h", *([64] * 8 + [-64] * 8)), 2)
DISCLOSURE = DISCLOSURE_TONE * 1000


def lever_call(*, min_words: int = 2, backchannels: bool = False, clear: bool | None = None) -> CompiledCall:
    config: dict[str, Any] = profile("pstn_c").model_dump(by_alias=True, exclude_none=True)
    if backchannels:
        config["user_turn_strategies"]["start"][0]["ignore"] = "backchannels"
    config["barge_in"]["min_words"] = min_words
    if clear is not None:
        config["barge_in"]["clear_during_non_interruptible"] = clear
    return compile_call(compile_inputs(turn_profile=TurnProfile.model_validate(config)))


def cleared(driven: Driven) -> int:
    return len(driven.media.events("clearAudio"))


async def until_playing(driven: Driven) -> None:
    async with asyncio.timeout(5):
        while not driven.media.events("playAudio"):
            await driven.media.send_silence(0.1)


async def next_clear_audio(driven: Driven, after: int) -> float:
    for _ in range(1000):
        if cleared(driven) > after:
            break
        await asyncio.sleep(0.01)
    return time.monotonic()


async def over_the_reply(driven: Driven, name: str, waited: list[float]) -> None:
    await driven.media.send_silence(0.6)
    await driven.media.send_audio(clip("haan_bataiye"))
    await until_playing(driven)
    await driven.media.send_silence(0.5)
    clear = asyncio.create_task(next_clear_audio(driven, cleared(driven)))
    began = time.monotonic()
    await driven.media.send_audio(clip(name))
    await driven.media.send_silence(1.0)
    waited.append(await asyncio.wait_for(clear, 3) - began if clear.done() else -1.0)
    clear.cancel()
    count = -1
    async with asyncio.timeout(10):
        while count != len(driven.media.events("playAudio")):
            count = len(driven.media.events("playAudio"))
            await driven.media.send_silence(0.6)
    await driven.media.disconnect()


async def test_backchannel_aware_start_interrupts_on_the_first_non_backchannel_word():
    script = FakeScript(transcripts=["haan bataiye", "haan ruko"], replies=[FakeTurn(LONG_REPLY), FakeTurn("ji.")])
    waited: list[float] = []
    driven = await drive(
        lever_call(min_words=1, backchannels=True),
        script,
        lambda driven: over_the_reply(driven, "haan_bataiye", waited),
    )
    assert waited[0] >= 2 * WORD_S
    assert driven.media.serializer.barge_ins == 1
    assert [turn.interrupted for turn in driven.record.turns if turn.role == "assistant"] == [True, False]


async def test_backchannels_alone_never_interrupt_under_the_lever():
    script = FakeScript(transcripts=["haan bataiye", "haan ji"], replies=[FakeTurn(LONG_REPLY)])
    waited: list[float] = []
    driven = await drive(
        lever_call(min_words=1, backchannels=True),
        script,
        lambda driven: over_the_reply(driven, "haan_bataiye", waited),
    )
    assert waited == [-1.0]
    assert driven.media.serializer.barge_ins == 0
    assert [(turn.spoken_text, turn.interrupted) for turn in driven.record.turns if turn.role == "assistant"] == [
        (LONG_REPLY, False)
    ]


async def test_plain_min_words_interrupts_on_the_first_backchannel():
    script = FakeScript(transcripts=["haan bataiye", "haan ruko"], replies=[FakeTurn(LONG_REPLY), FakeTurn("ji.")])
    waited: list[float] = []
    await drive(lever_call(min_words=1), script, lambda driven: over_the_reply(driven, "haan_bataiye", waited))
    assert 0 <= waited[0] < 2 * WORD_S


def disclosure_indexes(driven: Driven) -> tuple[list[int], list[int]]:
    sent = driven.media.sent
    tone = [
        index
        for index, message in enumerate(sent)
        if message.get("event") == "playAudio" and DISCLOSURE_TONE * 4 in base64.b64decode(message["media"]["payload"])
    ]
    clears = [index for index, message in enumerate(sent) if message.get("event") == "clearAudio"]
    return tone, clears


async def talk_over_the_disclosure(compiled: CompiledCall) -> Driven:
    script = FakeScript(transcripts=["ruko ruko ek minat"], replies=[FakeTurn("ji.")])

    async def connected(driven: Driven) -> None:
        await driven.handle.play_cached(DISCLOSURE, text="disclosure", interruptible=False)

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.4)
        await driven.media.send_audio(clip("ruko_ruko"))
        await driven.media.send_silence(2.5)
        await driven.media.disconnect()

    return await drive(compiled, script, caller, on_connected=connected)


def disclosure_bytes(driven: Driven) -> bytes:
    tone, _ = disclosure_indexes(driven)
    return b"".join(base64.b64decode(driven.media.sent[index]["media"]["payload"]) for index in tone)


async def test_disclosure_talk_over_sends_no_clear_audio_under_the_lever():
    driven = await talk_over_the_disclosure(lever_call(clear=False))
    tone, clears = disclosure_indexes(driven)
    assert DISCLOSURE in disclosure_bytes(driven)
    assert [index for index in clears if tone[0] < index < tone[-1]] == []
    assert [turn.spoken_text for turn in driven.record.turns if turn.role == "user"] == ["ruko ruko ek minat"]


async def test_default_profile_still_clears_during_the_disclosure():
    driven = await talk_over_the_disclosure(lever_call())
    tone, clears = disclosure_indexes(driven)
    assert DISCLOSURE in disclosure_bytes(driven)
    assert len([index for index in clears if tone[0] < index < tone[-1]]) == 1
