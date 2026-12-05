"""The spike's Pipecat pipeline: Plivo μ-law in and out, Sarvam STT and TTS, Claude Haiku, turns ended by Sarvam's endpointing."""

import asyncio
import json
import os
import signal
import time
import wave
from pathlib import Path

from fastapi import WebSocket
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import Frame, TTSSpeakFrame
from pipecat.observers.service_metrics_observer import ServiceMetricsObserver
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams
from pipecat.processors.audio.audio_buffer_processor import AudioBufferProcessor
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.serializers.plivo import PlivoFrameSerializer
from pipecat.services.anthropic.llm import AnthropicLLMService
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.transcriptions.language import Language
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport
from pipecat.turns.user_start import MinWordsUserTurnStartStrategy
from pipecat.turns.user_stop import ExternalUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner

from .capture import Capture
from .config import Settings

SYSTEM_PROMPT = (
    "You are a friendly assistant on a test phone call placed by a software developer. "
    "Reply in natural Hinglish (Hindi in Devanagari mixed with everyday English words) unless the caller speaks English. "
    "Keep every reply to one or two short sentences. Never use markdown, lists or emojis. "
    "You are an automated assistant and never claim to be human."
)
GREETING = "नमस्ते! यह एक test call है, मैं एक automated assistant हूँ। आप कैसे हैं?"
OUT_RATE = 8000


class CapturingPlivoSerializer(PlivoFrameSerializer):
    """Logs every raw inbound message, the first playAudio, and every other outbound event.

    Pipecat 1.12 emits clearAudio on every user-turn start, so a clearAudio alone isn't evidence
    of a real barge-in. We track the monotonic time of the last playAudio and stamp every
    clearAudio with bot_audio_age_ms: only a small value means the bot was actually interrupted.
    """

    def __init__(self, *args, capture: Capture, call_uuid: str, **kwargs):
        super().__init__(*args, **kwargs)
        self._capture = capture
        self._call_uuid = call_uuid
        self._sent_audio = False
        self._last_play_audio_at: float | None = None

    async def deserialize(self, data: str | bytes) -> Frame | None:
        raw = data if isinstance(data, str) else data.decode("utf-8", "replace")
        self._capture.record("ws_in", call_uuid=self._call_uuid, raw=raw)
        return await super().deserialize(data)

    async def serialize(self, frame: Frame) -> str | bytes | None:
        out = await super().serialize(frame)
        if isinstance(out, str):
            event = json.loads(out).get("event")
            if event == "playAudio":
                self._last_play_audio_at = time.monotonic()
                if not self._sent_audio:
                    self._sent_audio = True
                    self._capture.record("ws_out", call_uuid=self._call_uuid, event=event, first=True)
            elif event == "clearAudio":
                age_ms = (
                    round((time.monotonic() - self._last_play_audio_at) * 1000)
                    if self._last_play_audio_at is not None
                    else None
                )
                self._capture.record(
                    "ws_out", call_uuid=self._call_uuid, event=event, bot_audio_age_ms=age_ms
                )
            else:
                self._capture.record("ws_out", call_uuid=self._call_uuid, event=event)
        return out


def build_services(s: Settings) -> tuple[FrameProcessor, FrameProcessor, FrameProcessor]:
    stt = SarvamRealtimeSTTService(
        api_key=s.sarvam_api_key,
        sample_rate=s.in_rate,
        # Sarvam's server VAD, not ours: on 8 kHz PSTN audio upsampled to 16 kHz, local Silero caught only
        # 0.2-0.4 s of each short utterance, so manual boundaries clipped the speech (ADR 0001, first real call).
        endpointing="vad",
        keepalive_timeout=10.0,
        keepalive_interval=5.0,
        # Replay of the first working call: "fast" re-streams partials about every 0.5 s, the first word arriving
        # 0.30-0.72 s after onset (default 0.67-0.77 s), and a 500 ms silence window brings the final transcript
        # ~0.5 s earlier; transcripts were identical (ADR 0001).
        settings=SarvamRealtimeSTTService.Settings(
            model="saaras:v4", language_code="hi-IN", mode="codemix", stream_type="fast", silence_duration_ms=500
        ),
    )
    llm = AnthropicLLMService(
        api_key=s.anthropic_api_key,
        settings=AnthropicLLMService.Settings(
            model="claude-haiku-4-5", system_instruction=SYSTEM_PROMPT, max_tokens=200, temperature=0.3
        ),
    )
    tts = SarvamTTSService(
        api_key=s.sarvam_api_key,
        sample_rate=OUT_RATE,
        settings=SarvamTTSService.Settings(model="bulbul:v3", voice="priya", language=Language.HI_IN, pace=1.0),
    )
    return stt, llm, tts


def user_params() -> LLMUserAggregatorParams:
    """Turns start on Sarvam's streamed words and stop on Sarvam's endpointing (ADR 0001).

    Start: two words while the bot speaks (one otherwise), so a lone "haan" doesn't cut the bot off.
    Stop: Sarvam's speech_end plus its final transcript. Local Silero stays only because the Sarvam
    service times TTFB from it; on PSTN audio it misses short utterances, so it must not end turns.
    """
    return LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(params=VADParams(confidence=0.7, start_secs=0.4, stop_secs=0.2, min_volume=0.0)),
        user_turn_strategies=UserTurnStrategies(
            start=[MinWordsUserTurnStartStrategy(min_words=2, use_interim=True)],
            stop=[ExternalUserTurnStopStrategy(timeout=0.2)],
        ),
    )


def build_worker(
    transport: FastAPIWebsocketTransport,
    services: tuple[FrameProcessor, FrameProcessor, FrameProcessor],
    s: Settings,
    capture: Capture,
    call_uuid: str,
) -> tuple[PipelineWorker, AudioBufferProcessor]:
    stt, llm, tts = services
    context = LLMContext(messages=[{"role": "user", "content": "<call connected>"}])
    aggregators = LLMContextAggregatorPair(context, user_params=user_params())
    recorder = AudioBufferProcessor(sample_rate=OUT_RATE, num_channels=2)
    pipeline = Pipeline(
        [transport.input(), stt, aggregators.user(), llm, tts, transport.output(), recorder, aggregators.assistant()]
    )
    latency = UserBotLatencyObserver()
    metrics = ServiceMetricsObserver()
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=s.in_rate,
            audio_out_sample_rate=OUT_RATE,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
        idle_timeout_secs=120,
        enable_rtvi=False,
        observers=[latency, metrics],
    )

    @latency.event_handler("on_latency_measured")
    async def on_latency(_, seconds: float) -> None:
        capture.record("turn_latency", call_uuid=call_uuid, seconds=seconds)

    @latency.event_handler("on_latency_breakdown")
    async def on_breakdown(_, breakdown) -> None:
        capture.record("turn_breakdown", call_uuid=call_uuid, lines=breakdown.turn_contribution_lines())

    @latency.event_handler("on_first_bot_speech_latency")
    async def on_first_speech(_, seconds: float) -> None:
        capture.record("first_bot_speech", call_uuid=call_uuid, seconds=seconds)

    @metrics.event_handler("on_service_latency")
    async def on_service_latency(_, record) -> None:
        capture.record(
            "service_latency", call_uuid=call_uuid, processor=record.processor, model=record.model,
            metric=str(record.kind), seconds=record.seconds,
        )

    @metrics.event_handler("on_service_usage")
    async def on_service_usage(_, record) -> None:
        capture.record("service_usage", call_uuid=call_uuid, usage=record.model_dump(mode="json"))

    @recorder.event_handler("on_audio_data")
    async def on_audio(_, audio: bytes, sample_rate: int, num_channels: int) -> None:
        path = write_wav(s.capture_dir / "recordings" / f"{call_uuid}.wav", audio, sample_rate, num_channels)
        capture.record("recording", call_uuid=call_uuid, path=str(path), seconds=len(audio) / (2 * num_channels * sample_rate))

    @transport.event_handler("on_client_connected")
    async def on_connected(_, websocket) -> None:
        await recorder.start_recording()
        await worker.queue_frames([TTSSpeakFrame(GREETING)])

    return worker, recorder


def write_wav(path: Path, audio: bytes, sample_rate: int, num_channels: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(num_channels)
        f.setsampwidth(2)
        f.setframerate(sample_rate)
        f.writeframes(audio)
    return path


def make_run_call(s: Settings, capture: Capture, services_factory=build_services):
    async def run_call(websocket: WebSocket, start: dict, call_uuid: str, behaviour: tuple[str, float] | None) -> None:
        serializer = CapturingPlivoSerializer(
            stream_id=start.get("streamId", ""),
            call_id=start.get("callId"),
            params=PlivoFrameSerializer.InputParams(auto_hang_up=False),
            capture=capture,
            call_uuid=call_uuid,
        )
        transport = FastAPIWebsocketTransport(
            websocket=websocket,
            params=FastAPIWebsocketParams(
                audio_in_enabled=True, audio_out_enabled=True, add_wav_header=False, serializer=serializer
            ),
        )
        runner = WorkerRunner(handle_sigint=False)
        worker, recorder = build_worker(transport, services_factory(s), s, capture, call_uuid)
        capture.record(
            "call_started", call_uuid=call_uuid, in_rate=s.in_rate,
            behaviour=list(behaviour) if behaviour else None,
        )

        @transport.event_handler("on_client_disconnected")
        async def on_disconnected(_, ws) -> None:
            capture.record("ws_disconnected", call_uuid=call_uuid)
            await recorder.stop_recording()
            await runner.cancel()

        await runner.add_workers(worker)
        misbehaviour = (
            asyncio.create_task(misbehave(behaviour, runner, recorder, websocket, capture, call_uuid)) if behaviour else None
        )
        try:
            await runner.run()
        finally:
            if misbehaviour:
                misbehaviour.cancel()
            capture.record("call_ended", call_uuid=call_uuid)

    return run_call


async def misbehave(
    behaviour: tuple[str, float],
    runner: WorkerRunner,
    recorder: AudioBufferProcessor,
    websocket: WebSocket,
    capture: Capture,
    call_uuid: str,
) -> None:
    kind, after_s = behaviour
    await asyncio.sleep(after_s)
    capture.record("misbehave", call_uuid=call_uuid, action=kind)
    if kind == "kill_after":
        os.kill(os.getpid(), signal.SIGKILL)
    await recorder.stop_recording()
    await runner.cancel()
    try:
        await websocket.close()
    except RuntimeError:
        pass
