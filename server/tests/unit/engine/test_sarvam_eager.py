import asyncio

from pipecat.frames.frames import (
    EagerEndOfTurnCancelFrame,
    EagerTranscriptionFrame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    ProposedUserStartedSpeakingFrame,
    ProposedUserStoppedSpeakingFrame,
    TranscriptionFrame,
)
from pipecat.tests.utils import SleepFrame, run_test
from pipecat_strict import PIPECAT_STRICT
from sarvam_sim import drain, sarvam_server, send
from websockets.asyncio.server import ServerConnection

from kahiye.engine.pipeline import KahiyeSarvamSTT

pytestmark = PIPECAT_STRICT
TURN_FRAMES = (
    ProposedUserStartedSpeakingFrame,
    InterimTranscriptionFrame,
    ProposedUserStoppedSpeakingFrame,
    EagerTranscriptionFrame,
    EagerEndOfTurnCancelFrame,
    TranscriptionFrame,
)
GAP_S = 0.3


def sarvam(url: str, *, eager: bool, latencies: list[int] | None = None) -> KahiyeSarvamSTT:
    return KahiyeSarvamSTT(
        api_key="test",
        base_url=url,
        sample_rate=16000,
        enable_eager_end_of_turn=eager,
        on_final_latency=None if latencies is None else latencies.append,
    )


async def run(stt: KahiyeSarvamSTT) -> list[tuple[type, str]]:
    down, _ = await run_test(stt, frames_to_send=[InputAudioRawFrame(bytes(3200), 16000, 1), SleepFrame(GAP_S + 0.5)])
    return [(type(frame), getattr(frame, "text", "")) for frame in down if isinstance(frame, TURN_FRAMES)]


async def speech_end_then_final(socket: ServerConnection) -> None:
    await socket.recv()
    await send(
        socket,
        {"event": "vad.speech_start"},
        {"event": "transcript.partial", "text": "haan"},
        {"event": "transcript.partial", "text": "haan bataiye"},
        {"event": "vad.speech_end"},
    )
    await asyncio.sleep(GAP_S)
    await send(socket, {"event": "transcript.final", "text": "Haan, bataiye."})
    await drain(socket)


async def resumed_speech(socket: ServerConnection) -> None:
    await socket.recv()
    await send(
        socket,
        {"event": "vad.speech_start"},
        {"event": "transcript.partial", "text": "haan"},
        {"event": "vad.speech_end"},
        {"event": "vad.speech_start"},
        {"event": "transcript.partial", "text": "ruko"},
        {"event": "vad.speech_end"},
        {"event": "transcript.final", "text": "haan ruko"},
    )
    await drain(socket)


async def test_speech_end_pushes_the_latest_partial_as_the_eager_transcript():
    async with sarvam_server(speech_end_then_final) as url:
        frames = await run(sarvam(url, eager=True))
    assert frames == [
        (ProposedUserStartedSpeakingFrame, ""),
        (InterimTranscriptionFrame, "haan"),
        (InterimTranscriptionFrame, "haan bataiye"),
        (ProposedUserStoppedSpeakingFrame, ""),
        (EagerTranscriptionFrame, "haan bataiye"),
        (TranscriptionFrame, "Haan, bataiye."),
    ]


async def test_speech_start_withdraws_the_eager_transcript():
    async with sarvam_server(resumed_speech) as url:
        frames = await run(sarvam(url, eager=True))
    assert [kind for kind, _ in frames if kind in (EagerTranscriptionFrame, EagerEndOfTurnCancelFrame)] == [
        EagerTranscriptionFrame,
        EagerEndOfTurnCancelFrame,
        EagerTranscriptionFrame,
    ]


async def test_no_eager_transcript_unless_enabled():
    async with sarvam_server(speech_end_then_final) as url:
        frames = await run(sarvam(url, eager=False))
    assert EagerTranscriptionFrame not in [kind for kind, _ in frames]


async def test_speech_end_to_final_is_reported_per_turn():
    latencies: list[int] = []
    async with sarvam_server(speech_end_then_final) as url:
        await run(sarvam(url, eager=False, latencies=latencies))
    [latency] = latencies
    assert GAP_S * 1000 <= latency < GAP_S * 1000 + 150
