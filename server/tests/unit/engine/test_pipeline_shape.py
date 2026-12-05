import asyncio
from typing import Any

import audioop
import pytest
from call_driver import START, Driven, clip, drive
from compile_fixtures import compile_inputs
from pipecat.frames.frames import BotStartedSpeakingFrame, LLMContextFrame, OutputAudioRawFrame
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.pipeline.llm_switcher import LLMSwitcher
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.service_switcher import (
    ServiceSwitcher,
    ServiceSwitcherStrategyFailover,
    ServiceSwitcherStrategyManual,
)
from pipecat.pipeline.worker import ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_response_universal import LLMAssistantAggregator, LLMUserAggregator
from pipecat.processors.audio.audio_buffer_processor import AudioBufferProcessor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCInputTransport, SmallWebRTCOutputTransport
from pipecat.transports.websocket.fastapi import FastAPIWebsocketInputTransport, FastAPIWebsocketOutputTransport
from pipecat_strict import PIPECAT_STRICT

from kahiye.audio.speech import FAKE_PERIOD
from kahiye.compiler import compile_call
from kahiye.contracts import CompiledCall
from kahiye.core.settings import Settings
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeTurn
from kahiye.engine.media import FakeMedia, WebRTCMedia, WebRTCMeter
from kahiye.engine.pipeline import (
    CallHandle,
    CallHooks,
    KahiyeAnthropicLLMService,
    KahiyeSarvamSTT,
    KahiyeSarvamTTS,
    KahiyeServiceSwitcher,
    LiveProviders,
    Providers,
    build_call,
)
from kahiye.engine.processors import (
    AssistantTranscriptCollector,
    CachedAudioInjector,
    CallMetrics,
    ContextInitialProbe,
    OpenerGate,
    PhraseDetector,
    SpokenTextGuard,
    TTFTWatchdogIn,
    TTFTWatchdogOut,
    UserTranscriptCollector,
)
from kahiye.engine.record import CallRecord

pytestmark = PIPECAT_STRICT
COMPILED = compile_call(compile_inputs())
ORDER = [
    FastAPIWebsocketInputTransport,
    ServiceSwitcher,
    PhraseDetector,
    UserTranscriptCollector,
    LLMUserAggregator,
    OpenerGate,
    ContextInitialProbe,
    TTFTWatchdogIn,
    LLMSwitcher,
    TTFTWatchdogOut,
    SpokenTextGuard,
    KahiyeServiceSwitcher,
    CallMetrics,
    CachedAudioInjector,
    FastAPIWebsocketOutputTransport,
    AudioBufferProcessor,
    AssistantTranscriptCollector,
    LLMAssistantAggregator,
]


class Pushes(BaseObserver):
    def __init__(self) -> None:
        super().__init__()
        self.pushes: list[tuple[FrameProcessor, object, FrameDirection]] = []

    async def on_push_frame(self, data: FramePushed):
        self.pushes.append((data.destination, data.frame, data.direction))


async def noop() -> None:
    pass


async def ignore(message: str) -> None:
    pass


def processors(pipeline: Pipeline) -> list[FrameProcessor]:
    return [processor for processor in pipeline.processors if type(processor) in ORDER]


async def built(compiled: CompiledCall = COMPILED, providers: Providers | None = None) -> CallHandle:
    hooks = CallHooks(noop, lambda reason: None, lambda: None, lambda: None, ignore, noop)
    record = CallRecord(started=0)
    media = await FakeMedia.create(START)
    return build_call(compiled, media, providers or FakeProviders(FakeScript()), record, hooks)


async def until_closed(driven: Driven) -> None:
    while not driven.media.closed.is_set():
        await driven.media.send_silence(0.2)


async def test_pipeline_shape():
    pipeline = (await built()).pipeline
    ordered = processors(pipeline)
    assert [type(processor) for processor in ordered] == ORDER
    kinds = [type(processor) for processor in pipeline.processors]
    output = kinds.index(FastAPIWebsocketOutputTransport)
    assert kinds[output - 1] is CachedAudioInjector
    assert kinds.index(CallMetrics) < output < kinds.index(AudioBufferProcessor)
    stt, llm, tts = ordered[1], ordered[8], ordered[11]
    assert isinstance(stt, ServiceSwitcher) and isinstance(llm, LLMSwitcher) and type(tts) is KahiyeServiceSwitcher
    assert [type(switcher.strategy) for switcher in (stt, llm, tts)] == [
        ServiceSwitcherStrategyFailover,
        ServiceSwitcherStrategyManual,
        ServiceSwitcherStrategyFailover,
    ]
    assert [member._settings.model for member in llm.llms] == ["claude-haiku-4-5", "claude-sonnet-5"]


async def test_worker_continues_on_an_unusable_processor():
    assert (await built()).worker._processor_unusable_policy is ProcessorUnusablePolicy.CONTINUE

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("haan_bataiye"))
        async with asyncio.timeout(5):
            while not driven.script.fallback_requests:
                await driven.media.send_silence(0.2)
        await driven.media.send_silence(1.0)
        await driven.media.disconnect()

    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn(fail=True)])
    driven = await drive(COMPILED, script, caller)
    llm = processors(driven.handle.pipeline)[8]
    assert isinstance(llm, LLMSwitcher)
    assert [service.is_usable for service in llm.services] == [False, True]
    assert member(driven, 8) is llm.services[1]
    assert driven.ends == ["callee_hangup"]
    assert len(script.fallback_requests) == 1


async def test_live_stt_and_tts_switchers_hold_one_member():
    settings = Settings.model_validate(
        {"env": "test", "sarvam_api_key": "sarvam-test-key", "anthropic_api_key": "anthropic-test-key"}
    )
    ordered = processors((await built(providers=LiveProviders(settings))).pipeline)
    stt, llm, tts = ordered[1], ordered[8], ordered[11]
    assert isinstance(stt, ServiceSwitcher) and isinstance(llm, LLMSwitcher) and isinstance(tts, ServiceSwitcher)
    assert [type(member) for member in stt.services] == [KahiyeSarvamSTT]
    assert [type(member) for member in tts.services] == [KahiyeSarvamTTS]
    assert [type(member) for member in llm.services] == [KahiyeAnthropicLLMService, KahiyeAnthropicLLMService]


async def test_idle_timeout_comes_from_the_profile():
    assert (await built()).worker._idle_timeout_secs == COMPILED.turn_profile.config.silence.idle_timeout_s == 60
    config = COMPILED.turn_profile.config
    config = config.model_copy(update={"silence": config.silence.model_copy(update={"idle_timeout_s": 1})})
    compiled = COMPILED.model_copy(update={"turn_profile": COMPILED.turn_profile.model_copy(update={"config": config})})
    assert (await built(compiled)).worker._idle_timeout_secs == 1
    assert (await drive(compiled, FakeScript(), until_closed)).ends == ["silence"]


def member(driven: Driven, index: int) -> FrameProcessor:
    switcher = processors(driven.handle.pipeline)[index]
    assert isinstance(switcher, ServiceSwitcher)
    return switcher.strategy.active_service


async def test_an_inference_started_upstream_is_watched_and_the_primary_restored():
    async def push_upstream(driven: Driven) -> None:
        assistant = processors(driven.handle.pipeline)[-1]
        assert isinstance(assistant, LLMAssistantAggregator)
        await assistant.push_frame(LLMContextFrame(assistant.context), FrameDirection.UPSTREAM)

    def fallback_events(driven: Driven) -> list[dict[str, Any]]:
        return [event.payload for event in driven.record.events if event.type == "ttft_fallback"]

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await push_upstream(driven)
        for _ in range(30):
            if fallback_events(driven):
                break
            await driven.media.send_silence(0.2)
        await driven.media.send_silence(1.5)
        await push_upstream(driven)
        for _ in range(15):
            if len(driven.script.requests) >= 2:
                break
            await driven.media.send_silence(0.2)
        await driven.media.send_silence(0.5)
        await driven.media.disconnect()

    script = FakeScript(transcripts=[], replies=[FakeTurn("pehle wala jawab.", delay_s=10), FakeTurn("theek hai.")])
    driven = await drive(COMPILED, script, caller)
    assert [request.abandoned for request in script.requests] == [True, False]
    assert len(script.fallback_requests) == 1
    [event] = fallback_events(driven)
    assert event["cause"] == "slow" and 3400 <= event["waited_ms"] <= 3800
    assert driven.ends == ["callee_hangup"]


async def test_llm_completion_timeout_ends_the_call_as_a_provider_error():
    async def time_out(driven: Driven) -> None:
        await member(driven, 8)._call_event_handler("on_completion_timeout")

    driven = await drive(COMPILED, FakeScript(), until_closed, on_connected=time_out)
    assert driven.ends == ["provider_error: llm completion timed out after 6.0 s"]


async def test_an_stt_that_stops_being_usable_ends_the_call():
    async def drop_stt(driven: Driven) -> None:
        await member(driven, 1).set_usable(False)

    driven = await drive(COMPILED, FakeScript(), until_closed, on_connected=drop_stt)
    [end] = driven.ends
    assert end.startswith("provider_error: FakeSTT#") and end.endswith(" is no longer usable")


def test_deprecated_pipecat_api_fails_under_pipecat_strict():
    from pipecat.pipeline.task import PipelineTask

    with pytest.raises(DeprecationWarning, match="PipelineTask"):
        PipelineTask(Pipeline([]))


async def test_play_cached_audio_never_reaches_the_pipeline_head():
    pushes = Pushes()

    async def play(driven: Driven) -> None:
        driven.handle.worker.add_observer(pushes)
        await driven.handle.play_cached(audioop.lin2ulaw(FAKE_PERIOD * 4000, 2), text="disclosure", interruptible=False)

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(1.5)
        await driven.media.disconnect()

    driven = await drive(COMPILED, FakeScript(), caller, on_connected=play)
    ordered = processors(driven.handle.pipeline)
    head = set(ordered[:4])
    injected = [
        (where, direction) for where, frame, direction in pushes.pushes if isinstance(frame, OutputAudioRawFrame)
    ]
    assert injected and not any(where in head for where, _ in injected)
    assert all(direction is FrameDirection.DOWNSTREAM for _, direction in injected)
    upstream = [
        where
        for where, frame, direction in pushes.pushes
        if isinstance(frame, BotStartedSpeakingFrame) and direction is FrameDirection.UPSTREAM
    ]
    assert ordered[4] in upstream and ordered[1] in upstream
    assert len(driven.media.events("playAudio")) >= 20


async def test_call_handle_exposes_the_media_meter():
    media = await FakeMedia.create(START)
    handle = build_call(
        COMPILED,
        media,
        FakeProviders(FakeScript()),
        CallRecord(started=0),
        CallHooks(noop, lambda reason: None, lambda: None, lambda: None, ignore, noop),
    )
    assert media.meter is media.serializer
    assert handle.meter is media.serializer
    assert not hasattr(handle, "serializer")


async def test_web_pipeline_has_the_phone_shape():
    connection = SmallWebRTCConnection()
    try:
        media = WebRTCMedia(connection, narrowband=True, meter=WebRTCMeter())
        hooks = CallHooks(noop, lambda reason: None, lambda: None, lambda: None, ignore, noop)
        handle = build_call(COMPILED, media, FakeProviders(FakeScript()), CallRecord(started=0), hooks)
        web = [SmallWebRTCInputTransport, *ORDER[1:14], SmallWebRTCOutputTransport, *ORDER[15:]]
        assert [type(p) for p in handle.pipeline.processors if type(p) in web] == web
        assert handle.meter is media.meter
    finally:
        await connection.pc.close()
