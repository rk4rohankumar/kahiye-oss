from pathlib import Path

import audioop
from compile_fixtures import compile_inputs, profile
from pipecat.frames.frames import (
    ErrorFrame,
    FunctionCallResultFrame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    LLMUpdateSettingsFrame,
    ProposedUserStartedSpeakingFrame,
    ProposedUserStoppedSpeakingFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    TTSTextFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.worker import PipelineParams
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.settings import LLMSettings
from pipecat.tests.utils import run_test
from pipecat_strict import PIPECAT_STRICT

from kahiye.compiler import compile_call
from kahiye.engine.fakes import TTS_MS_PER_CHAR, WORD_S, FakeLLM, FakeProviders, FakeScript, FakeSTT, FakeTTS, FakeTurn

pytestmark = PIPECAT_STRICT
CLIPS = Path(__file__).parents[2] / "fixtures" / "audio"
SARVAM_EVENTS = (
    ProposedUserStartedSpeakingFrame,
    InterimTranscriptionFrame,
    ProposedUserStoppedSpeakingFrame,
    TranscriptionFrame,
)
CLIP_NAMES = {"haan", "ji", "theek_hai", "haan_bataiye", "ruko_ruko", "long_question"}


def pcm16k(ulaw: bytes) -> bytes:
    return audioop.ratecv(audioop.ulaw2lin(ulaw, 2), 2, 1, 8000, 16000, None)[0]


def audio_frames(pcm: bytes) -> list[InputAudioRawFrame]:
    return [InputAudioRawFrame(pcm[i : i + 640], 16000, 1) for i in range(0, len(pcm), 640)]


def test_clips_are_20ms_aligned_ulaw_of_the_expected_lengths():
    clips = {path.stem: path.read_bytes() for path in CLIPS.glob("*.ulaw")}
    assert set(clips) == CLIP_NAMES
    assert all(len(audio) % 160 == 0 and 0.25 <= len(audio) / 8000 <= 4.5 for audio in clips.values())


async def test_fake_stt_emulates_sarvam_server_vad_on_a_clip():
    stt = FakeSTT(transcripts=["haan bataiye"], silence_ms=500, language="hi-IN")
    speech = pcm16k((CLIPS / "haan_bataiye.ulaw").read_bytes()) + bytes(32000)
    down, up = await run_test(
        stt,
        frames_to_send=audio_frames(speech),
        pipeline_params=PipelineParams(audio_in_sample_rate=16000, enable_usage_metrics=True, enable_metrics=True),
    )
    events = [frame for frame in down if isinstance(frame, SARVAM_EVENTS)]
    assert [type(frame) for frame in events] == [
        ProposedUserStartedSpeakingFrame,
        InterimTranscriptionFrame,
        InterimTranscriptionFrame,
        ProposedUserStoppedSpeakingFrame,
        TranscriptionFrame,
    ]
    interims = [frame.text for frame in events if isinstance(frame, InterimTranscriptionFrame)]
    [final] = [frame for frame in events if isinstance(frame, TranscriptionFrame)]
    assert (interims, final.text, final.finalized, WORD_S) == (["haan", "haan bataiye"], "haan bataiye", True, 0.3)
    assert [type(frame) for frame in up if isinstance(frame, SARVAM_EVENTS)] == [
        ProposedUserStartedSpeakingFrame,
        ProposedUserStoppedSpeakingFrame,
    ]
    assert len(stt.finals) == 1


async def test_fake_stt_ends_a_segment_only_after_the_silence_window():
    stt = FakeSTT(transcripts=["ruko ruko", "haan"], silence_ms=500, language="hi-IN")
    ruko = pcm16k((CLIPS / "ruko_ruko.ulaw").read_bytes())
    speech = ruko + bytes(12800) + ruko + bytes(32000) + pcm16k((CLIPS / "haan.ulaw").read_bytes()) + bytes(32000)
    down, _ = await run_test(stt, frames_to_send=audio_frames(speech))
    finals = [frame.text for frame in down if isinstance(frame, TranscriptionFrame)]
    assert finals == ["ruko ruko", "haan"]


def test_fake_stt_declares_the_profile_rate():
    unset = FakeProviders(FakeScript()).stt(compile_call(compile_inputs()))
    assert unset._init_sample_rate is None
    narrow = profile("pstn_c").model_copy(
        update={"stt": profile("pstn_c").stt.model_copy(update={"sample_rate": 8000})}
    )
    assert FakeProviders(FakeScript()).stt(compile_call(compile_inputs(turn_profile=narrow)))._init_sample_rate == 8000


def test_fake_providers_build_a_primary_and_a_fallback_llm():
    script = FakeScript()
    primary, fallback = FakeProviders(script).llm_members(compile_call(compile_inputs()))
    assert (primary.requests, fallback.requests) == (script.requests, script.fallback_requests)
    assert primary.requests is not fallback.requests
    assert (primary._settings.model, fallback._settings.model) == ("claude-haiku-4-5", "claude-sonnet-5")
    assert [turn.text for turn in script.fallback_replies] == ["ji, bataiye."]


async def test_fake_stt_manual_mode_never_proposes():
    stt = FakeProviders(FakeScript(transcripts=["haan bataiye"])).stt(
        compile_call(compile_inputs(turn_profile=profile("pstn_b")))
    )
    speech = pcm16k((CLIPS / "haan_bataiye.ulaw").read_bytes()) + bytes(32000)
    down, up = await run_test(stt, frames_to_send=audio_frames(speech))
    assert [type(frame) for frame in [*down, *up] if isinstance(frame, SARVAM_EVENTS)] == [
        InterimTranscriptionFrame
    ] * 2
    assert stt.finals == []


async def test_fake_stt_manual_mode_finalises_on_the_local_vad_stop():
    stt = FakeSTT(transcripts=["haan bataiye"], silence_ms=None, language="hi-IN", endpointing="manual")
    speech = pcm16k((CLIPS / "haan_bataiye.ulaw").read_bytes()) + bytes(32000)
    down, _ = await run_test(stt, frames_to_send=[*audio_frames(speech), VADUserStoppedSpeakingFrame()])
    events = [frame for frame in down if isinstance(frame, (*SARVAM_EVENTS, VADUserStoppedSpeakingFrame))]
    assert [type(frame) for frame in events] == [
        InterimTranscriptionFrame,
        InterimTranscriptionFrame,
        VADUserStoppedSpeakingFrame,
        TranscriptionFrame,
    ]
    [final] = [frame for frame in events if isinstance(frame, TranscriptionFrame)]
    assert (final.text, final.finalized, len(stt.finals)) == ("haan bataiye", True, 1)


async def test_fake_llm_streams_text_and_calls_tools_as_scripted():
    llm = FakeLLM(
        replies=[FakeTurn("theek hai, boliye."), FakeTurn(tool=("end_call", {"reason": "goals_met"}))],
        model="claude-haiku-4-5",
    )
    calls = []

    async def end_call(params: FunctionCallParams) -> None:
        calls.append(params.arguments)
        await params.result_callback({"status": "ending"})

    llm.register_function("end_call", end_call)
    context = LLMContext(messages=[{"role": "user", "content": "<call connected>"}])
    down, _ = await run_test(llm, frames_to_send=[LLMContextFrame(context), LLMContextFrame(context)])
    texts = [frame.text for frame in down if isinstance(frame, LLMTextFrame)]
    assert texts == ["theek ", "hai, ", "boliye. "]
    assert [
        type(frame) for frame in down if isinstance(frame, (LLMFullResponseStartFrame, LLMFullResponseEndFrame))
    ] == [
        LLMFullResponseStartFrame,
        LLMFullResponseEndFrame,
    ] * 2
    assert calls == [{"reason": "goals_met"}]
    assert [frame.result for frame in down if isinstance(frame, FunctionCallResultFrame)] == [{"status": "ending"}]


async def test_fake_llm_records_each_request():
    llm = FakeLLM(replies=[FakeTurn("ji.")], model="claude-haiku-4-5")
    context = LLMContext(messages=[{"role": "user", "content": "<call connected>"}])
    settings = LLMUpdateSettingsFrame(delta=LLMSettings(system_instruction="You are Sahayak."))
    await run_test(llm, frames_to_send=[settings, LLMContextFrame(context)])
    [request] = llm.requests
    assert (request.system, request.messages, request.tools) == (
        "You are Sahayak.",
        [{"role": "user", "content": "<call connected>"}],
        [],
    )


async def test_fake_llm_failure_marks_it_unusable():
    llm = FakeLLM(replies=[FakeTurn(fail=True)], model="claude-haiku-4-5")
    _, up = await run_test(llm, frames_to_send=[LLMContextFrame(LLMContext())])
    [error] = [frame for frame in up if isinstance(frame, ErrorFrame)]
    assert (error.error, error.processor) == ("fake LLM failure", llm)
    assert llm.is_usable is False


async def test_fake_tts_duration_is_proportional_to_text():
    tts = FakeTTS(voice="shubh", language="hi-IN")
    down, _ = await run_test(tts, frames_to_send=[TTSSpeakFrame("theek hai.")])
    audio = b"".join(frame.audio for frame in down if isinstance(frame, TTSAudioRawFrame))
    assert len(audio) / 2 / 8000 == TTS_MS_PER_CHAR * 10 / 1000 == 0.6
    assert max(abs(sample) for sample in memoryview(audio).cast("h")) == 64
    assert [frame.text for frame in down if isinstance(frame, TTSTextFrame)] == ["theek hai."]
