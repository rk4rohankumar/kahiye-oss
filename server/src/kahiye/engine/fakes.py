import asyncio
import time
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import audioop
from pipecat.adapters.services.anthropic_adapter import AnthropicLLMAdapter
from pipecat.frames.frames import (
    Frame,
    FunctionCallFromLLM,
    InterimTranscriptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    ProposedUserStartedSpeakingFrame,
    ProposedUserStoppedSpeakingFrame,
    StartFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.metrics.metrics import LLMTokenUsage
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.llm_service import LLMService
from pipecat.services.settings import LLMSettings, STTSettings, TTSSettings
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService
from pipecat.turns.eager_end_of_turn_mixin import EagerEndOfTurnSTTServiceMixin
from pipecat.utils.time import time_now_iso8601

from kahiye.audio.speech import FAKE_PERIOD
from kahiye.contracts import CompiledCall

WORD_S = 0.3
SPEECH_RMS = 300
TTS_MS_PER_CHAR = 60
RATE = 8000


@dataclass
class FakeTurn:
    text: str = ""
    tool: tuple[str, dict[str, Any]] | None = None
    fail: bool = False
    delay_s: float = 0.0
    error: str | None = None
    timeout: bool = False


@dataclass
class FakeRequest:
    at: float
    system: str | None
    messages: list[dict[str, Any]]
    tools: list[str]
    abandoned: bool = False


@dataclass
class FakeScript:
    transcripts: list[str] = field(default_factory=lambda: ["haan ji"])
    replies: list[FakeTurn] = field(default_factory=lambda: [FakeTurn("theek hai.")])
    finals: list[float] = field(default_factory=list)
    requests: list[FakeRequest] = field(default_factory=list)
    fallback_replies: list[FakeTurn] = field(default_factory=lambda: [FakeTurn("ji, bataiye.")])
    fallback_requests: list[FakeRequest] = field(default_factory=list)
    stt_fail_at_s: float | None = None
    tts_fail_at_s: float | None = None
    final_delay_s: float = 0.0
    revisions: dict[str, str] = field(default_factory=dict)
    summaries: list[str | None] = field(default_factory=list)


async def fail_after(processor: FrameProcessor, seconds: float) -> None:
    await asyncio.sleep(seconds)
    await processor.push_error(f"{type(processor).__name__} failure", force_treat_as_permanent=True)


class FakeSTT(EagerEndOfTurnSTTServiceMixin, STTService):
    def __init__(
        self,
        *,
        transcripts: list[str],
        silence_ms: int | None,
        language: str,
        endpointing: Literal["vad", "manual"] = "vad",
        finals: list[float] | None = None,
        fail_at_s: float | None = None,
        final_delay_s: float = 0.0,
        revisions: dict[str, str] | None = None,
        **kwargs,
    ):
        super().__init__(settings=STTSettings(model="fake-stt", language=language), **kwargs)
        self._fail_at_s = fail_at_s
        self._failing: asyncio.Task | None = None
        self._final_delay_s = final_delay_s
        self._revisions = revisions or {}
        self._pending: asyncio.Task | None = None
        self._transcripts = list(transcripts)
        self._endpointing = endpointing
        self._silence_s = None if silence_ms is None else silence_ms / 1000
        self._speaking = False
        self._voiced_s = 0.0
        self._silent_s = 0.0
        self._words: list[str] = []
        self._sent_words = 0
        self.finals = [] if finals is None else finals
        self.on_final_latency: Callable[[int], None] | None = None
        self._speech_end_at: float | None = None

    def can_generate_metrics(self) -> bool:
        return True

    async def start(self, frame: StartFrame):
        await super().start(frame)
        if self._fail_at_s is not None:
            self._failing = self.create_task(fail_after(self, self._fail_at_s))

    async def cleanup(self):
        for task in (self._failing, self._pending):
            if task is not None:
                await self.cancel_task(task)
        await super().cleanup()

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, VADUserStoppedSpeakingFrame) and self._endpointing == "manual" and self._speaking:
            self._speaking, self._speech_end_at = False, time.monotonic()
            await self._finalise(self._words)

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame | None]:
        seconds = len(audio) / (2 * self.sample_rate)
        manual = self._endpointing == "manual"
        if audioop.rms(audio, 2) >= SPEECH_RMS:
            if not self._speaking:
                self._speaking, self._voiced_s = True, 0.0
                self._words = (self._transcripts.pop(0) if self._transcripts else "").split()
                self._sent_words = 0
                await self._cancel_eager_end_of_turn()
                if not manual:
                    await self.broadcast_frame(ProposedUserStartedSpeakingFrame)
            self._voiced_s += seconds
            self._silent_s = 0.0
            words = min(len(self._words), int(self._voiced_s / WORD_S))
            if words > self._sent_words:
                self._sent_words = words
                text = " ".join(self._words[:words])
                await self.push_frame(InterimTranscriptionFrame(text, "", time_now_iso8601()))
        elif self._speaking and not manual:
            self._silent_s += seconds
            assert self._silence_s is not None
            if self._silent_s >= self._silence_s:
                self._speaking, self._speech_end_at = False, time.monotonic()
                await self.broadcast_frame(ProposedUserStoppedSpeakingFrame)
                if self._sent_words:
                    await self._push_eager_end_of_turn(" ".join(self._words[: self._sent_words]), user_id="")
                if self._final_delay_s:
                    self._pending = self.create_task(self._finalise_after(self._words))
                else:
                    await self._finalise(self._words)
        yield None

    async def _finalise_after(self, words: list[str]) -> None:
        await asyncio.sleep(self._final_delay_s)
        self._pending = None
        await self._finalise(words)

    async def _finalise(self, words: list[str]) -> None:
        self._clear_eager_end_of_turn()
        await self.emit_stt_usage_metrics()
        if self._speech_end_at is not None and self.on_final_latency is not None:
            self.on_final_latency(round((time.monotonic() - self._speech_end_at) * 1000))
        self._speech_end_at = None
        if words:
            self.finals.append(time.monotonic())
            text = " ".join(words)
            await self.push_frame(
                TranscriptionFrame(self._revisions.get(text, text), "", time_now_iso8601(), finalized=True)
            )


class FakeLLM(LLMService):
    adapter_class = AnthropicLLMAdapter

    def __init__(
        self,
        *,
        replies: list[FakeTurn],
        model: str,
        requests: list[FakeRequest] | None = None,
        summaries: list[str | None] | None = None,
        **kwargs,
    ):
        super().__init__(settings=LLMSettings(model=model, system_instruction=None), **kwargs)
        self._replies = list(replies)
        self.requests = [] if requests is None else requests
        self.summaries = [] if summaries is None else summaries
        self.first_token_delay_s = 0.0

    def can_generate_metrics(self) -> bool:
        return True

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            await self._respond(frame.context)
        else:
            await self.push_frame(frame, direction)

    async def run_inference(
        self,
        context: LLMContext,
        max_tokens: int | None = None,
        system_instruction: str | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> str | None:
        self.summaries.append(system_instruction)
        return "The caller gave a reason and a day."

    async def abandon_inference(self) -> None:
        if self.requests:
            self.requests[-1].abandoned = True
        await self._start_interruption()
        await self.stop_all_metrics()

    async def _respond(self, context: LLMContext) -> None:
        system = self._settings.system_instruction
        tools = [tool.name for tool in context.tools.standard_tools] if context.tools else []
        messages = [dict(message) for message in context.get_messages() if isinstance(message, dict)]
        self.requests.append(
            FakeRequest(time.monotonic(), system if isinstance(system, str) else None, messages, tools)
        )
        turn = self._replies.pop(0) if self._replies else FakeTurn()
        await self.push_frame(LLMFullResponseStartFrame())
        await self.start_processing_metrics()
        await self.start_ttfb_metrics()
        try:
            if delay_s := self.first_token_delay_s + turn.delay_s:
                await asyncio.sleep(delay_s)
            if turn.fail:
                await self.push_error("fake LLM failure", force_treat_as_permanent=True)
                return
            await self.stop_ttfb_metrics()
            for word in turn.text.split(" ") if turn.text else []:
                await self._push_llm_text(word + " ")
            if turn.tool:
                name, arguments = turn.tool
                call = FunctionCallFromLLM(
                    function_name=name, tool_call_id=f"toolu_{len(self.requests)}", arguments=arguments, context=context
                )
                await self.run_function_calls([call])
            if turn.error:
                await self.push_error(turn.error)
            if turn.timeout:
                await self._call_event_handler("on_completion_timeout")
        finally:
            await self.stop_processing_metrics()
            await self.push_frame(LLMFullResponseEndFrame())
            tokens = len(turn.text.split())
            usage = LLMTokenUsage(prompt_tokens=10, completion_tokens=tokens, total_tokens=10 + tokens)
            await self.start_llm_usage_metrics(usage)


class FakeTTS(TTSService):
    def __init__(self, *, voice: str, language: str, fail_at_s: float | None = None, **kwargs):
        super().__init__(
            sample_rate=RATE,
            push_start_frame=True,
            push_stop_frames=True,
            settings=TTSSettings(model="fake-tts", voice=voice, language=language),
            **kwargs,
        )
        self._fail_at_s = fail_at_s
        self._failing: asyncio.Task | None = None

    def can_generate_metrics(self) -> bool:
        return True

    async def start(self, frame: StartFrame):
        await super().start(frame)
        if self._fail_at_s is not None:
            self._failing = self.create_task(fail_after(self, self._fail_at_s))

    async def cleanup(self):
        if self._failing is not None:
            await self.cancel_task(self._failing)
        await super().cleanup()

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None]:
        await self.start_tts_usage_metrics(text)
        audio = FAKE_PERIOD * (TTS_MS_PER_CHAR * len(text) // 2)
        yield TTSAudioRawFrame(audio, RATE, 1, context_id=context_id)


class FakeProviders:
    def __init__(self, script: FakeScript):
        self.script = script

    def stt(self, compiled: CompiledCall) -> FakeSTT:
        config, script = compiled.turn_profile.config, self.script
        profile = config.stt
        return FakeSTT(
            transcripts=script.transcripts,
            silence_ms=profile.silence_duration_ms,
            language=compiled.language.pinned,
            endpointing=profile.sarvam_endpointing,
            enable_eager_end_of_turn=any(stop.type == "eager_external" for stop in config.user_turn_strategies.stop),
            final_delay_s=script.final_delay_s,
            revisions=script.revisions,
            finals=script.finals,
            fail_at_s=script.stt_fail_at_s,
            sample_rate=profile.sample_rate,
        )

    def stt_members(self, compiled: CompiledCall) -> list[FrameProcessor]:
        return [self.stt(compiled)]

    def tts_members(self, compiled: CompiledCall) -> list[FrameProcessor]:
        return [self.tts(compiled)]

    def llm_members(self, compiled: CompiledCall) -> list[FakeLLM]:
        plan, script = compiled.providers.llm, self.script
        primary = FakeLLM(
            replies=script.replies, model=plan.primary.model, requests=script.requests, summaries=script.summaries
        )
        fallbacks = [
            FakeLLM(replies=script.fallback_replies, model=params.model, requests=script.fallback_requests)
            for params in plan.fallbacks
        ]
        return [primary, *fallbacks]

    def tts(self, compiled: CompiledCall) -> FakeTTS:
        pinned = compiled.language.pinned
        return FakeTTS(
            voice=compiled.providers.tts[pinned].speaker, language=pinned, fail_at_s=self.script.tts_fail_at_s
        )
