import asyncio
import contextlib
import string
import time
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, get_args

import anthropic
import structlog
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.flows import FlowManager
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    EndFrame,
    ErrorFrame,
    Frame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    LLMMessagesAppendFrame,
    LLMRunFrame,
    STTUpdateSettingsFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    TTSUpdateSettingsFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.llm_switcher import LLMSwitcher
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.service_switcher import (
    ServiceSwitcher,
    ServiceSwitcherStrategyFailover,
    ServiceSwitcherStrategyManual,
)
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams
from pipecat.processors.audio.audio_buffer_processor import AudioBufferProcessor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.anthropic.llm import AnthropicLLMService
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.services.settings import STTSettings
from pipecat.services.tts_service import InterruptibleTTSService, TextAggregationMode
from pipecat.services.websocket_service import ReportErrorCallback
from pipecat.transcriptions.language import Language
from pipecat.turns.eager_end_of_turn_mixin import EagerEndOfTurnSTTServiceMixin
from pipecat.turns.types import ProcessFrameResult
from pipecat.turns.user_mute import BaseUserMuteStrategy
from pipecat.turns.user_start import BaseUserTurnStartStrategy, MinWordsUserTurnStartStrategy
from pipecat.turns.user_stop import (
    BaseUserTurnStopStrategy,
    EagerUserTurnStopStrategy,
    ExternalUserTurnStopStrategy,
    NormalizedMatch,
    SpeechTimeoutUserTurnStopStrategy,
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner

from kahiye.contracts import BuiltinToolName, CompiledCall, Locale, TurnProfile, Voice
from kahiye.contracts.compiled import LlmParams, PhraseSet, SttPlan
from kahiye.contracts.turn_profile import (
    EagerExternalStop,
    ExternalStop,
    SmartTurnStop,
    SpeechTimeoutStop,
    StopStrategy,
)
from kahiye.core.settings import Settings
from kahiye.engine import faults
from kahiye.engine.binder import BasicTools, CallTools, entry_node, platform_note
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeSTT
from kahiye.engine.media import CallMedia, MediaMeter
from kahiye.engine.processors import (
    AssistantTranscriptCollector,
    BotSpeechLog,
    CachedAudioInjector,
    CallMetrics,
    ContextInitialProbe,
    OpenerGate,
    PhraseDetector,
    SpokenTextGuard,
    TTFTWatchdog,
    TurnTimer,
    UserStopWatch,
    UserTranscriptCollector,
)
from kahiye.engine.record import CallRecord

logger = structlog.get_logger()

IN_RATE = 16000
INTERRUPT_WAIT_S = 1.0
HARD_CANCEL_STEP_S = 0.5
HARD_CANCEL_CLEANUP_S = 5.0
OUT_RATE = 8000
STT_KEEPALIVE_TIMEOUT_S = 10.0
STT_KEEPALIVE_INTERVAL_S = 5.0
STT_RECONNECT_BACKOFF_S = (0.5, 1.0)
STT_STALL_S = 10.0
STT_TRANSCRIBING_EVENTS = frozenset({"transcript.partial", "transcript.final", "vad.speech_start", "vad.speech_end"})
LLM_TIMEOUT_S = 6.0
NO_BARGE_IN_WORDS = 10_000
WORD_PUNCTUATION = string.punctuation + "\u0964\u0965"
THINKING = {"disabled": "disabled", "adaptive_low": "adaptive"}


class PipelineBuildError(Exception):
    pass


def in_rate(profile: TurnProfile) -> int:
    return profile.stt.sample_rate or IN_RATE


class Providers(Protocol):
    def stt_members(self, compiled: CompiledCall) -> list[FrameProcessor]: ...

    def llm_members(self, compiled: CompiledCall) -> list[Any]: ...

    def tts_members(self, compiled: CompiledCall) -> list[FrameProcessor]: ...


class KahiyeAnthropicLLMService(AnthropicLLMService):
    async def abandon_inference(self) -> None:
        await self._start_interruption()
        await self.stop_all_metrics()


class KahiyeSarvamSTT(EagerEndOfTurnSTTServiceMixin, SarvamRealtimeSTTService):
    def __init__(
        self,
        *,
        enable_eager_end_of_turn: bool,
        on_final_latency: Callable[[int], None] | None = None,
        on_reconnect: Callable[[int, str], None] | None = None,
        **kwargs,
    ):
        super().__init__(
            enable_eager_end_of_turn=enable_eager_end_of_turn, eager_match_policy=NormalizedMatch(), **kwargs
        )
        self.on_final_latency = on_final_latency
        self.on_reconnect = on_reconnect
        self._partial = ""
        self._speech_end_at: float | None = None
        self._heard_at = 0.0
        self._audio_at = 0.0
        self._pinged_at = 0.0
        self._heard = 0

    async def _receive_task_handler(self, report_error: ReportErrorCallback):
        attempt = 0
        while True:
            heard = self._heard
            cause = await self._receive_until_drop()
            if self._heard > heard:
                attempt = 0
            if self._disconnecting or not self.is_usable or attempt == len(STT_RECONNECT_BACKOFF_S):
                break
            attempt += 1
            socket = self._websocket
            logger.info(
                "stt_socket_closed",
                attempt=attempt,
                cause=cause,
                code=getattr(socket, "close_code", None),
                reason=getattr(socket, "close_reason", None),
            )
            if self.on_reconnect is not None:
                self.on_reconnect(attempt, cause)
            await asyncio.sleep(STT_RECONNECT_BACKOFF_S[attempt - 1])
            await self._disconnect_websocket()
            await self._connect_websocket()
        await self._complete_active_utterance()
        if not self._disconnecting:
            await self.set_usable(False)

    async def _receive_until_drop(self) -> str:
        self._heard_at = self._pinged_at = time.monotonic()
        receive = asyncio.ensure_future(self._receive_messages())
        watch = asyncio.ensure_future(self._watch_stall())
        try:
            done, _ = await asyncio.wait({receive, watch}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            receive.cancel()
            watch.cancel()
        await asyncio.gather(receive, watch, return_exceptions=True)
        return "stalled" if watch in done else "closed"

    async def _watch_stall(self) -> None:
        while True:
            await asyncio.sleep(STT_STALL_S / 10)
            now = time.monotonic()
            if now - self._heard_at >= STT_STALL_S and now - self._audio_at < STT_STALL_S:
                return
            if now - max(self._heard_at, self._pinged_at) >= STT_KEEPALIVE_INTERVAL_S:
                self._pinged_at = now
                with contextlib.suppress(Exception):
                    await self._send_json({"event": "ping"})

    async def _handle_message(self, message: dict[str, Any]):
        self._heard_at = time.monotonic()
        if message.get("event") in STT_TRANSCRIBING_EVENTS:
            self._heard += 1
        await super()._handle_message(message)

    async def _send_audio_chunk(self, chunk: bytes):
        await super()._send_audio_chunk(chunk)
        self._audio_at = time.monotonic()

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, VADUserStoppedSpeakingFrame) and self._endpointing == "manual":
            self._speech_end_at = time.monotonic()

    async def _handle_speech_start(self, message: dict[str, Any]):
        await self._cancel_eager_end_of_turn()
        self._partial = ""
        await super()._handle_speech_start(message)

    async def _handle_partial_transcript(self, message: dict[str, Any]):
        self._partial = (message.get("text") or "").strip() or self._partial
        await super()._handle_partial_transcript(message)

    async def _handle_speech_end(self, message: dict[str, Any]):
        await super()._handle_speech_end(message)
        self._speech_end_at = time.monotonic()
        if self._partial:
            await self._push_eager_end_of_turn(self._partial, user_id=self._user_id)

    async def _handle_final_transcript(self, message: dict[str, Any]):
        self._clear_eager_end_of_turn()
        if self._speech_end_at is not None and self.on_final_latency is not None:
            self.on_final_latency(round((time.monotonic() - self._speech_end_at) * 1000))
        self._speech_end_at = None
        await super()._handle_final_transcript(message)


class KahiyeSarvamTTS(SarvamTTSService):
    def __init__(self, *, interrupt_first: bool = False, **kwargs):
        super().__init__(**kwargs)
        self.interrupt_first = interrupt_first
        self._sent_early: InterruptionFrame | None = None
        self._held = ""

    async def _send_text(self, text: str):
        # Bulbul rejects a text message with no letter in it (400 "Text must contain at least
        # one character from the allowed languages") and the socket then stops producing audio.
        # Token aggregation sends lone punctuation, so it rides along with the next piece.
        text = self._held + text
        if not any(ch.isalpha() for ch in text):
            self._held = text
            return
        self._held = ""
        await super()._send_text(text)

    async def flush_audio(self, context_id: str | None = None):
        self._held = ""
        await super().flush_audio(context_id)

    async def _handle_interruption(self, frame: InterruptionFrame, direction: FrameDirection):
        self._held = ""
        if not self.interrupt_first:
            await super()._handle_interruption(frame, direction)
            return
        reconnect = self._bot_speaking or self._tts_started
        self._tts_started = False
        await super(InterruptibleTTSService, self)._handle_interruption(frame, direction)
        await self.push_frame(frame, direction)
        self._sent_early = frame
        if reconnect:
            await self._disconnect()
            await self._connect()

    async def push_frame(self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM):
        if frame is self._sent_early:
            self._sent_early = None
            return
        await super().push_frame(frame, direction)


class KahiyeServiceSwitcher(ServiceSwitcher):
    """A switcher whose EndFrame does not hold its branches' output.

    ParallelPipeline buffers everything a branch emits and pauses its own input
    while an EndFrame is inside the branches. A TTS that pauses frame
    processing until its audio has played keeps the EndFrame queued behind that
    audio, which is now buffered and never plays, and the BotStoppedSpeakingFrame
    that would resume it is held at the paused input: the farewell is never
    heard and the pipeline never ends. Only the active member produces output,
    so the EndFrame is merely counted and leaves once every branch has
    delivered it.
    """

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        if not isinstance(frame, EndFrame):
            await super().process_frame(frame, direction)
            return
        await FrameProcessor.process_frame(self, frame, direction)
        self._frame_counter[frame.id] = len(self.processors)
        for pipeline in self.processors:
            await pipeline.queue_frame(frame, direction)


def eager(profile: TurnProfile) -> bool:
    return any(isinstance(entry, EagerExternalStop) for entry in profile.user_turn_strategies.stop)


def sarvam_stt(api_key: str, plan: SttPlan, profile: TurnProfile) -> KahiyeSarvamSTT:
    turn = profile.stt
    fields: dict[str, Any] = {"model": plan.model, "language_code": plan.language_code, "mode": plan.mode}
    optional = {
        "stream_type": turn.stream_type,
        "silence_duration_ms": turn.silence_duration_ms,
        "threshold": turn.threshold,
        "min_speech_duration_ms": turn.min_speech_duration_ms,
        "prompt": plan.prompt,
    }
    fields |= {name: value for name, value in optional.items() if value}
    return KahiyeSarvamSTT(
        api_key=api_key,
        enable_eager_end_of_turn=eager(profile),
        sample_rate=in_rate(profile),
        endpointing=turn.sarvam_endpointing,
        prefix_padding_ms=turn.prefix_padding_ms,
        keepalive_timeout=STT_KEEPALIVE_TIMEOUT_S,
        keepalive_interval=STT_KEEPALIVE_INTERVAL_S,
        settings=SarvamRealtimeSTTService.Settings(**fields),
    )


class LiveProviders:
    def __init__(self, settings: Settings):
        self.settings = settings

    def _key(self, field: str, name: str) -> str:
        if (secret := getattr(self.settings, field)) is None:
            raise PipelineBuildError(f"missing settings: {name}")
        return secret.get_secret_value()

    def stt_members(self, compiled: CompiledCall) -> list[FrameProcessor]:
        return [self.stt(compiled)]

    def tts_members(self, compiled: CompiledCall) -> list[FrameProcessor]:
        return [self.tts(compiled)]

    def stt(self, compiled: CompiledCall) -> KahiyeSarvamSTT:
        api_key = self._key("sarvam_api_key", "KAHIYE_SARVAM_API_KEY")
        return sarvam_stt(api_key, compiled.providers.stt, compiled.turn_profile.config)

    def llm_members(self, compiled: CompiledCall) -> list[KahiyeAnthropicLLMService]:
        plan = compiled.providers.llm
        return [self._llm(params) for params in [plan.primary, *plan.fallbacks]]

    def _llm(self, params: LlmParams) -> KahiyeAnthropicLLMService:
        key = self._key("anthropic_api_key", "KAHIYE_ANTHROPIC_API_KEY")
        fields: dict[str, Any] = {"model": params.model, "max_tokens": params.max_tokens, "enable_prompt_caching": True}
        if params.temperature is not None:
            fields["temperature"] = params.temperature
        if params.thinking is not None:
            fields["thinking"] = AnthropicLLMService.ThinkingConfig(type=THINKING[params.thinking])
        if params.effort is not None:
            fields["extra"] = {"output_config": {"effort": params.effort}}
        return KahiyeAnthropicLLMService(
            api_key=key,
            settings=AnthropicLLMService.Settings(**fields),
            client=anthropic.AsyncAnthropic(api_key=key, timeout=LLM_TIMEOUT_S, max_retries=0),
            retry_on_timeout=False,
        )

    def tts(self, compiled: CompiledCall) -> KahiyeSarvamTTS:
        pinned = compiled.language.pinned
        voice = compiled.providers.tts[pinned]
        fields: dict[str, Any] = {
            "model": voice.model,
            "voice": voice.speaker,
            "language": Language(pinned),
            "pace": 1.0 if voice.pace is None else voice.pace,
        }
        if voice.temperature is not None:
            fields["temperature"] = voice.temperature
        levers = compiled.turn_profile.config.tts
        if levers is not None and levers.min_buffer_size is not None:
            fields["min_buffer_size"] = levers.min_buffer_size
        token = levers is not None and levers.text_aggregation == "token"
        return KahiyeSarvamTTS(
            api_key=self._key("sarvam_api_key", "KAHIYE_SARVAM_API_KEY"),
            interrupt_first=levers is not None and levers.interrupt_first is True,
            sample_rate=OUT_RATE,
            text_aggregation_mode=TextAggregationMode.TOKEN if token else TextAggregationMode.SENTENCE,
            settings=SarvamTTSService.Settings(**fields),
        )


def providers_for(settings: Settings) -> LiveProviders | FakeProviders:
    return FakeProviders(FakeScript()) if settings.provider_mode == "fake" else LiveProviders(settings)


class VADMinSpeechUserTurnStartStrategy(BaseUserTurnStartStrategy):
    def __init__(self, *, min_speech_s: float, while_bot_speaks: bool = True, **kwargs):
        super().__init__(**kwargs)
        self.min_speech_s = min_speech_s
        self.while_bot_speaks = while_bot_speaks
        self._bot_speaking = False
        self._timer: asyncio.Task | None = None

    async def process_frame(self, frame: Frame) -> ProcessFrameResult:
        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            if not self._bot_speaking:
                await self.trigger_user_turn_started()
                return ProcessFrameResult.STOP
            if self.while_bot_speaks and self._timer is None:
                self._timer = self.create_task(self._fire_after_min_speech())
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            await self._disarm()
        return ProcessFrameResult.CONTINUE

    async def _fire_after_min_speech(self) -> None:
        await asyncio.sleep(self.min_speech_s)
        self._timer = None
        await self.trigger_user_turn_started()

    async def _disarm(self) -> None:
        if self._timer is not None:
            timer, self._timer = self._timer, None
            await self.cancel_task(timer)

    async def handle_user_turn_started(self):
        await self._disarm()

    async def cleanup(self):
        await self._disarm()
        await super().cleanup()


class BackchannelMinWordsUserTurnStartStrategy(MinWordsUserTurnStartStrategy):
    def __init__(self, *, min_words: int, use_interim: bool, ignore_words: frozenset[str], **kwargs):
        super().__init__(min_words=min_words, use_interim=use_interim, **kwargs)
        self.ignore_words = ignore_words

    async def _handle_transcription(self, frame: TranscriptionFrame | InterimTranscriptionFrame) -> ProcessFrameResult:
        if not self._bot_speaking:
            return await super()._handle_transcription(frame)
        words = [word.strip(WORD_PUNCTUATION) for word in frame.text.casefold().split()]
        if len([word for word in words if word and word not in self.ignore_words]) >= self._min_words:
            await self.trigger_user_turn_started()
            return ProcessFrameResult.STOP
        await self.trigger_reset_aggregation()
        return ProcessFrameResult.CONTINUE


class DegradedMute(BaseUserMuteStrategy):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.muted = False

    async def process_frame(self, frame: Frame) -> bool:
        return self.muted


def stop_strategies(entry: StopStrategy) -> list[BaseUserTurnStopStrategy]:
    if isinstance(entry, ExternalStop):
        return [ExternalUserTurnStopStrategy(timeout=entry.timeout_s)]
    if isinstance(entry, EagerExternalStop):
        return [
            EagerUserTurnStopStrategy(
                match_policy=NormalizedMatch(), speculation_timeout=entry.speculation_timeout_s, timeout=entry.timeout_s
            )
        ]
    if isinstance(entry, SpeechTimeoutStop):
        return [SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=entry.seconds)]
    assert isinstance(entry, SmartTurnStop)
    return [
        TurnAnalyzerUserTurnStopStrategy(turn_analyzer=LocalSmartTurnAnalyzerV3()),
        SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=entry.fallback_timeout_s),
    ]


def user_params(
    profile: TurnProfile, mute: DegradedMute, backchannels: Sequence[str] = (), idle_timeout_s: float = 0
) -> LLMUserAggregatorParams:
    vad, barge_in = profile.vad, profile.barge_in
    start: list[BaseUserTurnStartStrategy] = []
    for entry in profile.user_turn_strategies.start:
        if entry.type == "min_words":
            min_words = barge_in.min_words if barge_in.enabled else NO_BARGE_IN_WORDS
            if entry.ignore == "backchannels":
                ignore = frozenset(word.casefold() for word in backchannels)
                start.append(
                    BackchannelMinWordsUserTurnStartStrategy(
                        min_words=min_words, use_interim=entry.use_interim, ignore_words=ignore
                    )
                )
            else:
                start.append(MinWordsUserTurnStartStrategy(min_words=min_words, use_interim=entry.use_interim))
        else:
            start.append(
                VADMinSpeechUserTurnStartStrategy(min_speech_s=barge_in.min_speech_s, while_bot_speaks=barge_in.enabled)
            )
    stop = [strategy for entry in profile.user_turn_strategies.stop for strategy in stop_strategies(entry)]
    return LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(
            params=VADParams(
                confidence=vad.confidence, start_secs=vad.start_secs, stop_secs=vad.stop_secs, min_volume=vad.min_volume
            )
        ),
        user_turn_strategies=UserTurnStrategies(start=start, stop=stop),
        user_mute_strategies=[mute],
        empty_user_turn=None,
        user_idle_timeout=idle_timeout_s,
    )


@dataclass
class CallHooks:
    on_connected: Callable[[], Awaitable[None]]
    on_end_call: Callable[[str], object]
    on_disconnected: Callable[[], None]
    on_idle: Callable[[], None]
    on_degraded: Callable[[str], Awaitable[None]]
    play_filler: Callable[[], Awaitable[None]]
    on_user_idle: Callable[[], Awaitable[None]] | None = None
    on_user_turn: Callable[[], None] | None = None
    on_phrase: Callable[[str, str], Awaitable[None]] | None = None


class CallHandle:
    def __init__(
        self,
        *,
        pipeline: Pipeline,
        worker: PipelineWorker,
        runner: WorkerRunner,
        flow: FlowManager,
        entry: Any,
        injector: CachedAudioInjector,
        recorder: AudioBufferProcessor,
        meter: MediaMeter,
        metrics: CallMetrics,
        timer: TurnTimer,
        user_stopped: asyncio.Event,
        stt: ServiceSwitcher,
        tts: ServiceSwitcher,
        mute: DegradedMute,
        watchdog: TTFTWatchdog,
        guard: SpokenTextGuard,
        gate: OpenerGate,
        stt_fault: Callable[[], Coroutine[Any, Any, None]] | None,
        record: CallRecord,
        assistant: Any,
    ):
        self.pipeline = pipeline
        self.worker = worker
        self.runner = runner
        self.flow = flow
        self.entry = entry
        self.injector = injector
        self.recorder = recorder
        self.meter = meter
        self.metrics = metrics
        self.timer = timer
        self.user_stopped = user_stopped
        self.stt = stt
        self.tts = tts
        self.mute = mute
        self.watchdog = watchdog
        self.guard = guard
        self.gate = gate
        self.stt_fault = stt_fault
        self.record = record
        self.assistant = assistant
        self.recording: bytes | None = None
        self.discarded = False
        self.running: asyncio.Task[None] | None = None

        @recorder.event_handler("on_audio_data")
        async def on_audio_data(_, audio: bytes, sample_rate: int, num_channels: int) -> None:
            if not self.discarded:
                self.recording = audio

    async def run(self) -> None:
        await self.runner.add_workers(self.worker)
        self.running = asyncio.create_task(self.runner.run())
        try:
            await asyncio.wait({self.running})
        except asyncio.CancelledError:
            self.running.cancel()
            raise
        if not self.running.cancelled():
            self.running.result()
            return
        try:
            await asyncio.wait_for(self.pipeline.cleanup(), HARD_CANCEL_CLEANUP_S)
        except Exception as err:
            logger.error("pipeline_cleanup_failed", error=repr(err))

    @property
    def tool_pending(self) -> bool:
        return self.assistant.has_function_calls_in_progress

    @property
    def finished(self) -> bool:
        return self.running is not None and self.running.done()

    async def end(self) -> None:
        await self.worker.queue_frame(EndFrame())

    async def cancel(self) -> None:
        await self.runner.cancel()

    async def hard_cancel(self) -> None:
        while self.running is not None and not self.running.done():
            self.running.cancel()
            await asyncio.wait({self.running}, timeout=HARD_CANCEL_STEP_S)

    async def play_cached(self, ulaw: bytes, *, text: str, interruptible: bool) -> None:
        await self.injector.play(ulaw, text=text, interruptible=interruptible)

    def tts_usable(self) -> bool:
        return self.tts.is_usable

    def mute_user(self) -> None:
        self.mute.muted = True

    async def interrupt_bot(self) -> None:
        self.meter.ending = True
        self.guard.closed = True
        self.injector.interrupted.clear()
        await self.worker.queue_frame(InterruptionFrame())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.injector.interrupted.wait(), INTERRUPT_WAIT_S)

    async def speak(self, text: str) -> None:
        await self.worker.queue_frame(TTSSpeakFrame(text, append_to_context=False))

    async def note(self, kind: str, text: str) -> None:
        self.record.add_event("platform_note", {"kind": kind, "text": text})
        frame = LLMMessagesAppendFrame([platform_note(kind, text)], run_llm=False)
        frame.interruptible = False
        await self.worker.queue_frame(frame)

    async def switch_language(self, locale: Locale, voice: Voice) -> None:
        language = Language(locale)
        tts = SarvamTTSService.Settings(voice=voice.speaker, language=language)
        if voice.pace is not None:
            tts.pace = voice.pace
        await self.worker.queue_frame(STTUpdateSettingsFrame(delta=STTSettings(language=language)))
        await self.worker.queue_frame(TTSUpdateSettingsFrame(delta=tts))

    async def run_llm(self) -> None:
        await self.worker.queue_frame(LLMRunFrame())

    def open_gate(self) -> int:
        self.gate.armed = False
        return self.gate.dropped

    async def start_recording(self) -> None:
        await self.recorder.start_recording()

    async def discard_recording(self) -> None:
        self.discarded = True
        await self.recorder.stop_recording()
        self.recording = None

    async def initialize_flow(self) -> None:
        await self.flow.initialize(self.entry)


def opening_wait_s(compiled: CompiledCall) -> float | None:
    if (opening := compiled.policies.opening) is not None:
        return opening.wait_s if opening.mode == "wait_for_user" else None
    opener = compiled.turn_profile.config.outbound_opener
    if compiled.call.direction == "outbound" and opener.mode == "wait_for_user":
        return opener.wait_s
    return None


def phrase_sets(compiled: CompiledCall) -> dict[str, list[str]]:
    policies, allowed = compiled.policies, compiled.language.allowed
    sets: dict[str, PhraseSet] = {"opt_out": policies.opt_out}
    if policies.recording:
        sets["decline_recording"] = policies.decline_recording
    if policies.escalation.enabled:
        sets["escalation"] = policies.escalation
    return {name: [p for locale in allowed for p in phrases.phrases.get(locale, [])] for name, phrases in sets.items()}


def names(switcher: ServiceSwitcher) -> list[str]:
    return [service.name for service in switcher.services]


def build_call(
    compiled: CompiledCall,
    media: CallMedia,
    providers: Providers,
    record: CallRecord,
    hooks: CallHooks,
    tools: CallTools | None = None,
) -> CallHandle:
    profile = compiled.turn_profile.config
    stt = ServiceSwitcher(providers.stt_members(compiled), strategy_type=ServiceSwitcherStrategyFailover)
    members = providers.llm_members(compiled)
    llm = LLMSwitcher(llms=members, strategy_type=ServiceSwitcherStrategyManual)
    tts = KahiyeServiceSwitcher(providers.tts_members(compiled), strategy_type=ServiceSwitcherStrategyFailover)
    transport, mute = media.transport(), DegradedMute()
    params = user_params(profile, mute, compiled.policies.backchannels, compiled.policies.limits.silence_probe_s)
    aggregators = LLMContextAggregatorPair(LLMContext(), user_params=params)
    metrics = CallMetrics(stt=names(stt), llm=names(llm), tts=names(tts))
    speech_log = BotSpeechLog()
    injector = CachedAudioInjector(record, speech_log)
    if profile.barge_in.clear_during_non_interruptible is False:
        media.meter.holding = lambda: injector.non_interruptible_playing
    recorder = AudioBufferProcessor(sample_rate=OUT_RATE, num_channels=2)
    stt_fault = faults.install(compiled, members, stt, record)
    watchdog = TTFTWatchdog(
        switcher=llm,
        threshold_s=compiled.providers.llm.ttft_watchdog_s,
        record=record,
        play_filler=hooks.play_filler,
        degrade=hooks.on_degraded,
    )
    timer, watch = TurnTimer(record=record, switches=lambda: watchdog.switches), UserStopWatch(injector)
    timer.watch(aggregators.user())

    def reconnected(attempt: int, cause: str) -> None:
        record.add_event("stt_reconnect", {"attempt": attempt, "cause": cause})

    for member in stt.services:
        if isinstance(member, KahiyeSarvamSTT | FakeSTT):
            member.on_final_latency = timer.final_latency
        if isinstance(member, KahiyeSarvamSTT):
            member.on_reconnect = reconnected
    media.meter.emit = record.add_event
    tool_names = sorted(set(get_args(BuiltinToolName)) | {tool.name for tool in compiled.tools})
    guard = SpokenTextGuard(record=record, tool_names=tool_names, model=lambda: str(llm.active_llm._settings.model))

    async def on_phrase(name: str, phrase: str) -> None:
        if hooks.on_phrase is not None:
            await hooks.on_phrase(name, phrase)

    detector = PhraseDetector(phrase_sets(compiled), compiled.language.allowed, speech_log, on_phrase, record)
    gate = OpenerGate()
    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            detector,
            UserTranscriptCollector(record),
            aggregators.user(),
            gate,
            ContextInitialProbe(record),
            watchdog.before(),
            llm,
            watchdog.after(),
            guard,
            tts,
            metrics,
            injector,
            transport.output(),
            recorder,
            AssistantTranscriptCollector(record, speech_log),
            aggregators.assistant(),
        ]
    )
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=in_rate(profile),
            audio_out_sample_rate=OUT_RATE,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
        idle_timeout_secs=profile.silence.idle_timeout_s,
        cancel_on_idle_timeout=False,
        enable_rtvi=False,
        processor_unusable_policy=ProcessorUnusablePolicy.CONTINUE,
        observers=[timer, watch],
    )
    runner = WorkerRunner(handle_sigint=False)
    flow = FlowManager(llm=llm, context_aggregator=aggregators, worker=worker)
    entry = entry_node(compiled, tools or BasicTools(compiled, record.add_event, hooks.on_end_call))

    @transport.event_handler("on_client_connected")
    async def on_client_connected(_, websocket: Any) -> None:
        await hooks.on_connected()

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(_, websocket: Any) -> None:
        hooks.on_disconnected()
        await runner.cancel()

    @aggregators.user().event_handler("on_user_turn_idle")
    async def on_user_turn_idle(_) -> None:
        if hooks.on_user_idle is not None:
            await hooks.on_user_idle()

    @aggregators.user().event_handler("on_user_turn_started")
    async def on_user_turn_started(_, strategy: Any) -> None:
        if hooks.on_user_turn is not None:
            hooks.on_user_turn()

    @worker.event_handler("on_idle_timeout")
    async def on_idle_timeout(_) -> None:
        if watchdog.pending:
            return
        hooks.on_idle()
        await runner.cancel()

    @worker.event_handler("on_pipeline_error")
    async def on_pipeline_error(_, frame: ErrorFrame) -> None:
        if frame.processor is not None and not frame.processor.is_usable:
            await hooks.on_degraded(frame.error)

    async def on_completion_timeout(member: Any) -> None:
        await watchdog.on_llm_timeout(member, f"llm completion timed out after {LLM_TIMEOUT_S} s")

    for member in llm.services:
        member.add_event_handler("on_completion_timeout", on_completion_timeout)

    def degrade_when_unusable(switcher: ServiceSwitcher) -> None:
        async def on_usable_changed(service: FrameProcessor, usable: bool) -> None:
            if not switcher.is_usable:
                await hooks.on_degraded(f"{service.name} is no longer usable")

        for service in switcher.services:
            service.add_event_handler("on_usable_changed", on_usable_changed)

    degrade_when_unusable(stt)
    degrade_when_unusable(tts)

    return CallHandle(
        pipeline=pipeline,
        worker=worker,
        runner=runner,
        flow=flow,
        entry=entry,
        injector=injector,
        recorder=recorder,
        meter=media.meter,
        metrics=metrics,
        timer=timer,
        user_stopped=watch.stopped,
        stt=stt,
        tts=tts,
        mute=mute,
        watchdog=watchdog,
        guard=guard,
        gate=gate,
        stt_fault=stt_fault,
        record=record,
        assistant=aggregators.assistant(),
    )
