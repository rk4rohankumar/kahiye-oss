import struct
import time
from dataclasses import asdict

import audioop
import pytest
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    MetricsFrame,
    OutputAudioRawFrame,
    ProposedUserStartedSpeakingFrame,
    ProposedUserStoppedSpeakingFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TTSTextFrame,
    UserStoppedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.metrics.metrics import (
    LLMTokenUsage,
    LLMUsageMetricsData,
    STTUsage,
    STTUsageMetricsData,
    TTFBMetricsData,
    TTSUsageMetricsData,
)
from pipecat.observers.base_observer import FramePushed
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator, LLMUserAggregatorParams
from pipecat.processors.frame_processor import FrameDirection
from pipecat.tests.utils import SleepFrame, run_test
from pipecat.turns.user_start import VADUserTurnStartStrategy
from pipecat.turns.user_stop import ExternalUserTurnStopStrategy, SpeechTimeoutUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.utils.time import time_now_iso8601
from pipecat_strict import PIPECAT_STRICT

from kahiye.engine.processors import (
    CHUNK_MS,
    AssistantTranscriptCollector,
    CachedAudioInjector,
    CallMetrics,
    TurnTimer,
    TurnTiming,
    UserStopWatch,
    UserTranscriptCollector,
    metrics_summary,
    percentile,
)
from kahiye.engine.record import CallRecord

pytestmark = PIPECAT_STRICT
TONE = audioop.lin2ulaw(struct.pack("<16h", *([64] * 8 + [-64] * 8)) * 500, 2)


def text_frame(text: str, *, append_to_context: bool = True) -> TTSTextFrame:
    frame = TTSTextFrame(text, aggregated_by="sentence")
    frame.append_to_context = append_to_context
    return frame


async def test_injector_holds_audio_until_start_frame():
    record = CallRecord(started=0)
    injector = CachedAudioInjector(record)
    await injector.play(TONE, text="disclosure", interruptible=False)
    down, up = await run_test(injector, frames_to_send=[])
    assert CHUNK_MS == 20
    assert [type(frame) for frame in down] == [TTSAudioRawFrame] * 50 + [TTSStoppedFrame]
    assert up == []


async def test_injector_marks_frames_interruptible_as_asked():
    injector = CachedAudioInjector(CallRecord(started=0))
    await injector.play(TONE[:800], text="disclosure", interruptible=False)
    await injector.play(TONE[:800], text="greeting", interruptible=True)
    down, _ = await run_test(injector, frames_to_send=[])
    assert [frame.interruptible for frame in down] == [False] * 6 + [True] * 6


async def test_injector_decodes_ulaw_to_8k_pcm_of_the_same_duration():
    injector = CachedAudioInjector(CallRecord(started=0))
    await injector.play(TONE, text="disclosure", interruptible=True)
    down, _ = await run_test(injector, frames_to_send=[])
    audio = [frame for frame in down if isinstance(frame, OutputAudioRawFrame)]
    assert {(frame.sample_rate, frame.num_channels, len(frame.audio)) for frame in audio} == {(8000, 1, 320)}
    pcm = b"".join(frame.audio for frame in audio)
    assert len(pcm) == 2 * len(TONE) and audioop.lin2ulaw(pcm, 2) == TONE


async def test_injector_records_a_system_turn():
    record = CallRecord(started=0)
    injector = CachedAudioInjector(record)
    await injector.play(TONE, text="disclosure", interruptible=False)
    await injector.play(TONE[:800], text="greeting", interruptible=True)
    assert [turn.spoken_text for turn in record.turns] == ["disclosure"]
    await run_test(injector, frames_to_send=[])
    first, second = record.turns
    assert (first.seq, first.role, first.source, first.spoken_text, first.interrupted) == (
        1,
        "assistant",
        "system",
        "disclosure",
        False,
    )
    assert (second.seq, second.spoken_text, second.interrupted) == (2, "greeting", False)
    assert first.t_start_ms is not None and second.t_start_ms is not None
    assert (first.t_end_ms, second.t_start_ms, second.t_end_ms) == (
        first.t_start_ms + 1000,
        first.t_start_ms + 1000,
        first.t_start_ms + 1100,
    )


async def test_injector_records_a_clip_cut_by_an_interruption_as_interrupted():
    record = CallRecord(started=0)
    injector = CachedAudioInjector(record)
    await injector.play(TONE[:400], text="pehla.", interruptible=True)
    await injector.play(TONE * 2, text="doosra.", interruptible=True)
    await run_test(injector, frames_to_send=[SleepFrame(0.3), InterruptionFrame()])
    assert [(turn.seq, turn.spoken_text, turn.interrupted) for turn in record.turns] == [
        (1, "pehla.", False),
        (2, "", True),
    ]
    cut = record.turns[1]
    assert cut.t_start_ms is not None and cut.t_end_ms is not None
    assert cut.t_start_ms == record.turns[0].t_end_ms and 250 <= cut.t_end_ms - cut.t_start_ms < 2000


async def test_injector_never_pushes_audio_upstream():
    injector = CachedAudioInjector(CallRecord(started=0))
    await injector.play(TONE, text="disclosure", interruptible=False)
    _, up = await run_test(
        injector, frames_to_send=[InterruptionFrame()], frames_to_send_direction=FrameDirection.UPSTREAM
    )
    assert [type(frame) for frame in up] == [InterruptionFrame]


async def test_user_collector_records_finals_only():
    record = CallRecord(started=0)
    frames = [
        ProposedUserStartedSpeakingFrame(),
        InterimTranscriptionFrame("haan", "", ""),
        SleepFrame(0.1),
        TranscriptionFrame("haan bataiye", "", "", finalized=True),
        TranscriptionFrame("  ", "", ""),
    ]
    down, _ = await run_test(UserTranscriptCollector(record), frames_to_send=frames)
    assert [type(frame) for frame in down] == [
        ProposedUserStartedSpeakingFrame,
        InterimTranscriptionFrame,
        TranscriptionFrame,
        TranscriptionFrame,
    ]
    [turn] = record.turns
    assert (turn.role, turn.source, turn.spoken_text) == ("user", "user", "haan bataiye")
    assert turn.t_start_ms is not None and turn.t_end_ms is not None and turn.t_end_ms - turn.t_start_ms >= 100


async def test_assistant_collector_truncates_at_an_interruption():
    record = CallRecord(started=0)
    frames = [
        TTSStartedFrame(),
        text_frame("pehla vaakya."),
        SleepFrame(0.05),
        InterruptionFrame(),
        SleepFrame(0.05),
        TTSStartedFrame(),
        text_frame("theek hai."),
        text_frame("boliye."),
        TTSStoppedFrame(),
        TTSStartedFrame(),
        text_frame("namaste.", append_to_context=False),
        TTSStoppedFrame(),
        TTSStoppedFrame(),
    ]
    await run_test(AssistantTranscriptCollector(record), frames_to_send=frames)
    assert [(t.seq, t.source, t.spoken_text, t.interrupted) for t in record.turns] == [
        (1, "llm", "pehla vaakya.", True),
        (2, "llm", "theek hai. boliye.", False),
        (3, "system", "namaste.", False),
    ]


async def test_call_metrics_summarise_ttfb_and_usage():
    metrics = CallMetrics(stt=["FakeSTT#0"], llm=["FakeLLM#0", "FakeLLM#1"], tts=["FakeTTS#0"])
    usage = LLMTokenUsage(
        prompt_tokens=100,
        completion_tokens=20,
        total_tokens=150,
        cache_read_input_tokens=30,
        cache_creation_input_tokens=0,
    )
    data = [
        TTFBMetricsData(processor="FakeLLM#0", value=0.0),
        TTFBMetricsData(processor="FakeLLM#0", value=0.4),
        TTFBMetricsData(processor="FakeLLM#0", value=0.6),
        TTFBMetricsData(processor="FakeLLM#1", value=0.5),
        TTFBMetricsData(processor="FakeTTS#0", value=0.25),
        TTFBMetricsData(processor="FakeSTT#0", value=0.5),
        TTFBMetricsData(processor="Other#0", value=9.0),
        LLMUsageMetricsData(processor="FakeLLM#0", value=usage),
        LLMUsageMetricsData(processor="FakeLLM#0", value=usage),
        TTSUsageMetricsData(processor="FakeTTS#0", value=42),
        STTUsageMetricsData(processor="FakeSTT#0", value=STTUsage(audio_seconds=12.6)),
    ]
    down, _ = await run_test(metrics, frames_to_send=[MetricsFrame(data=data)])
    assert [type(frame) for frame in down] == [MetricsFrame]
    timer = TurnTimer()
    timer.latencies_ms = [900, 1100, 1500]
    assert metrics_summary(metrics, timer) == (
        {
            "turn_p50": 1100,
            "turn_p95": 1500,
            "stt_final_p50": 500,
            "stt_final_p95": 500,
            "llm_ttft_p50": 500,
            "llm_ttft_p95": 600,
            "tts_ttfb_p50": 250,
            "tts_ttfb_p95": 250,
        },
        {
            "llm_input_tokens": 200,
            "llm_output_tokens": 40,
            "llm_cache_read_input_tokens": 60,
            "llm_cache_creation_input_tokens": 0,
            "tts_characters": 42,
            "stt_seconds": 13,
        },
    )


async def test_turn_timer_uses_the_earliest_stop_signal():
    timer = TurnTimer()
    frames = [
        ProposedUserStartedSpeakingFrame(),
        VADUserStoppedSpeakingFrame(),
        SleepFrame(0.2),
        ProposedUserStoppedSpeakingFrame(),
        SleepFrame(0.2),
        BotStartedSpeakingFrame(),
        BotStartedSpeakingFrame(),
    ]
    await run_test(CallMetrics(stt=["a"], llm=["b"], tts=["c"]), frames_to_send=frames, observers=[timer])
    [latency] = timer.latencies_ms
    assert 380 <= latency < 600


async def test_user_stop_watch_sets_on_the_aggregator_stop_at_its_hop():
    first, second = CallMetrics(stt=["a"], llm=["b"], tts=["c"]), CallMetrics(stt=["a"], llm=["b"], tts=["c"])
    proposed, elsewhere, watch = UserStopWatch(first), UserStopWatch(first), UserStopWatch(second)
    frames = [ProposedUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(), ProposedUserStoppedSpeakingFrame()]
    await run_test(first, frames_to_send=frames, observers=[proposed])
    await run_test(second, frames_to_send=[UserStoppedSpeakingFrame()], observers=[elsewhere, watch])
    assert (proposed.stopped.is_set(), elsewhere.stopped.is_set(), watch.stopped.is_set()) == (False, False, True)


@pytest.mark.parametrize(
    ("values", "p50", "p95"), [([], None, None), ([7], 7, 7), (list(range(1, 11)), 5, 10), ([3, 1, 2], 2, 3)]
)
def test_percentile_nearest_rank(values, p50, p95):
    assert (percentile(values, 50), percentile(values, 95)) == (p50, p95)


def aggregator(stop: list, *, stop_timeout_s: float = 5.0) -> LLMUserAggregator:
    strategies = UserTurnStrategies(start=[VADUserTurnStartStrategy()], stop=stop)
    params = LLMUserAggregatorParams(user_turn_strategies=strategies, user_turn_stop_timeout=stop_timeout_s)
    return LLMUserAggregator(LLMContext(), params=params)


def spoken_turn(wait_s: float) -> list:
    final = TranscriptionFrame("haan ji", "", time_now_iso8601(), finalized=True)
    return [
        VADUserStartedSpeakingFrame(),
        final,
        VADUserStoppedSpeakingFrame(),
        SleepFrame(wait_s),
        BotStartedSpeakingFrame(),
    ]


async def test_turn_timing_records_the_strategy_that_ended_the_turn():
    record = CallRecord(started=time.monotonic())
    timer, user = TurnTimer(record=record), aggregator([SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=0.1)])
    timer.watch(user)
    timer.final_latency(120)
    await run_test(user, frames_to_send=spoken_turn(0.4), observers=[timer])
    [timing] = timer.timings
    assert (timing.ended_by, timing.speech_end_to_final_ms, timing.fallback) == (
        "SpeechTimeoutUserTurnStopStrategy",
        120,
        False,
    )
    assert 380 <= timing.latency_ms < 600 and timer.latencies_ms == [timing.latency_ms]
    assert [(event.type, event.payload) for event in record.events] == [("turn_timing", asdict(timing))]


async def test_stop_timeout_is_recorded_when_no_strategy_fires():
    timer, user = TurnTimer(), aggregator([ExternalUserTurnStopStrategy()], stop_timeout_s=0.3)
    timer.watch(user)
    await run_test(user, frames_to_send=spoken_turn(0.6), observers=[timer])
    [timing] = timer.timings
    assert (timing.ended_by, timing.speech_end_to_final_ms) == ("stop_timeout", None)


async def test_fallback_turns_are_flagged():
    switches = [0]
    timer, source = TurnTimer(switches=lambda: switches[0]), CallMetrics(stt=["a"], llm=["b"], tts=["c"])

    async def push(frame) -> None:
        await timer.on_push_frame(FramePushed(source, source, frame, FrameDirection.DOWNSTREAM, 0))

    for switched in (0, 1, 0):
        await push(VADUserStoppedSpeakingFrame())
        switches[0] += switched
        await push(BotStartedSpeakingFrame())
    assert [timing.fallback for timing in timer.timings] == [False, True, False]
    assert {timing.ended_by for timing in timer.timings} == {"unknown"}


async def test_an_unanswered_utterance_leaves_no_timing_for_the_next_turn():
    timer, source = TurnTimer(), CallMetrics(stt=["a"], llm=["b"], tts=["c"])

    async def push(frame) -> None:
        await timer.on_push_frame(FramePushed(source, source, frame, FrameDirection.DOWNSTREAM, 0))

    await push(VADUserStartedSpeakingFrame())
    await push(VADUserStoppedSpeakingFrame())
    timer.final_latency(420)
    timer._ended_by = "ExternalUserTurnStopStrategy"
    await push(VADUserStartedSpeakingFrame())
    await push(VADUserStoppedSpeakingFrame())
    await push(BotStartedSpeakingFrame())
    [timing] = timer.timings
    assert (timing.speech_end_to_final_ms, timing.ended_by) == (None, "unknown")


def test_metrics_summary_adds_the_turn_timing_keys():
    timer = TurnTimer()
    timer.timings = [
        TurnTiming(900, "ExternalUserTurnStopStrategy", 150, False),
        TurnTiming(5400, "stop_timeout", None, False),
        TurnTiming(1200, "ExternalUserTurnStopStrategy", 400, True),
    ]
    latency, _ = metrics_summary(CallMetrics(stt=["a"], llm=["b"], tts=["c"]), timer)
    assert latency == {"speech_end_to_final_p50": 150, "speech_end_to_final_p95": 400, "stop_timeout_turns": 1}
