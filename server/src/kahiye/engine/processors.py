import asyncio
import json
import math
import re
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

import audioop
from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    CancelFrame,
    EagerEndOfTurnCancelFrame,
    EndFrame,
    ErrorFrame,
    Frame,
    FunctionCallInProgressFrame,
    FunctionCallsStartedFrame,
    InterruptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    LLMThoughtEndFrame,
    LLMThoughtStartFrame,
    LLMThoughtTextFrame,
    LLMUpdateSettingsFrame,
    ManuallySwitchServiceFrame,
    MetricsFrame,
    ProposedUserStartedSpeakingFrame,
    ProposedUserStoppedSpeakingFrame,
    StartFrame,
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
    LLMUsageMetricsData,
    MetricsData,
    STTUsageMetricsData,
    TTFBMetricsData,
    TTSUsageMetricsData,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.utils.types import is_given

from kahiye.compiler import find_phrase
from kahiye.contracts import Locale
from kahiye.engine.record import CallRecord

CHUNK_MS = 20
ECHO_WINDOW_S = 1.4
RATE = 8000
USER_STARTS = (VADUserStartedSpeakingFrame, ProposedUserStartedSpeakingFrame)
USER_STOPS = (VADUserStoppedSpeakingFrame, ProposedUserStoppedSpeakingFrame)
FIRST_TOKENS = (LLMTextFrame, FunctionCallsStartedFrame)
LLM_OUTPUT = (
    LLMTextFrame,
    LLMFullResponseEndFrame,
    FunctionCallsStartedFrame,
    FunctionCallInProgressFrame,
    LLMThoughtStartFrame,
    LLMThoughtTextFrame,
    LLMThoughtEndFrame,
)


@dataclass(frozen=True)
class Clip:
    seq: int
    start_ms: int
    end_ms: int
    text: str


class BotSpeechLog:
    def __init__(self) -> None:
        self.lines: list[tuple[str, int, int]] = []
        self.current = ""

    def add(self, text: str, start_ms: int, end_ms: int) -> None:
        self.lines.append((text, start_ms, end_ms))

    def speaking(self, text: str) -> None:
        self.current = text

    def echoed(self, phrase: str, at_ms: int, locales: Sequence[Locale | None] = (None,)) -> bool:
        # Bot lines are code-mixed, so a phrase counts as echoed under any allowed locale's normalisation.
        since = at_ms - round(ECHO_WINDOW_S * 1000)
        heard = [text for text, start, end in self.lines if start <= at_ms and end >= since] + [self.current]
        return any(find_phrase(text, [phrase], locale) for text in heard for locale in locales)


class PhraseDetector(FrameProcessor):
    def __init__(
        self,
        sets: Mapping[str, Sequence[str]],
        locales: Sequence[Locale],
        log: BotSpeechLog,
        on_match: Callable[[str, str], Coroutine[Any, Any, None]],
        record: CallRecord,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.sets, self.locales, self.log, self.on_match, self.record = sets, locales, log, on_match, record
        self.fired: set[str] = set()

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame) and frame.text.strip():
            self.detect(frame.text)
        await self.push_frame(frame, direction)

    def detect(self, text: str) -> None:
        at = self.record.elapsed_ms()
        for name, phrases in self.sets.items():
            if name in self.fired:
                continue
            found = ((phrase, locale) for locale in self.locales if (phrase := find_phrase(text, phrases, locale)))
            if (match := next(found, None)) is None:
                continue
            phrase, _ = match
            if self.log.echoed(phrase, at, self.locales):
                self.record.add_event("phrase_echo_suppressed", {"set": name, "phrase": phrase})
                continue
            self.fired.add(name)
            self.record.add_event("phrase_detected", {"set": name, "phrase": phrase})
            self.create_task(self.on_match(name, phrase))


class OpenerGate(FrameProcessor):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.armed = False
        self.dropped = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if self.armed and isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
            self.dropped += 1
            return
        await self.push_frame(frame, direction)


class CachedAudioInjector(FrameProcessor):
    def __init__(self, record: CallRecord, log: BotSpeechLog | None = None, **kwargs):
        super().__init__(**kwargs)
        self.record = record
        self.log = log
        self._started = False
        self._pending: list[Frame] = []
        self._queued_until_ms = 0
        self._held_until_ms = 0
        self._clips: list[Clip] = []
        self.interrupted = asyncio.Event()

    @property
    def non_interruptible_playing(self) -> bool:
        return self.record.elapsed_ms() < self._held_until_ms

    async def play(self, ulaw: bytes, *, text: str, interruptible: bool) -> None:
        pcm = audioop.ulaw2lin(ulaw, 2)
        size = RATE * CHUNK_MS // 1000 * 2
        frames: list[Frame] = [TTSAudioRawFrame(pcm[i : i + size], RATE, 1) for i in range(0, len(pcm), size)]
        frames.append(TTSStoppedFrame())
        for frame in frames:
            frame.interruptible = interruptible
        start = max(self.record.elapsed_ms(), self._queued_until_ms)
        end = self._queued_until_ms = start + len(pcm) * 1000 // (2 * RATE)
        if self.log is not None:
            self.log.add(text, start, end)
        if interruptible:
            self._clips.append(Clip(self.record.next_turn_seq(), start, end, text))
        else:
            self._held_until_ms = end
            self.record.add_turn("assistant", "system", text, t_start_ms=start, t_end_ms=end)
        if not self._started:
            self._pending += frames
            return
        for frame in frames:
            await self.push_frame(frame)

    @property
    def queued_until_ms(self) -> int:
        return self._queued_until_ms

    def queued_s(self) -> float:
        return max(self._queued_until_ms - self.record.elapsed_ms(), 0) / 1000

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, StartFrame):
            self._started = True
            pending, self._pending = self._pending, []
            for queued in pending:
                await self.push_frame(queued)
        now = self.record.elapsed_ms()
        interrupted = isinstance(frame, InterruptionFrame) and direction == FrameDirection.DOWNSTREAM
        if interrupted:
            self.interrupted.set()
        if interrupted or isinstance(frame, (EndFrame, CancelFrame)):
            done, self._clips = self._clips, []
        else:
            done = [clip for clip in self._clips if clip.end_ms <= now]
            self._clips = self._clips[len(done) :]
        for clip in done:
            cut = interrupted and clip.end_ms > now
            self.record.add_turn(
                "assistant",
                "system",
                "" if cut else clip.text,
                interrupted=cut,
                t_start_ms=min(clip.start_ms, now) if cut else clip.start_ms,
                t_end_ms=now if cut else clip.end_ms,
                seq=clip.seq,
            )
        if interrupted:
            self._queued_until_ms = max(now, self._held_until_ms)


class UserTranscriptCollector(FrameProcessor):
    def __init__(self, record: CallRecord, **kwargs):
        super().__init__(**kwargs)
        self.record = record
        self._started_ms: int | None = None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, USER_STARTS) and self._started_ms is None:
            self._started_ms = self.record.elapsed_ms()
        elif isinstance(frame, TranscriptionFrame) and frame.text.strip():
            now = self.record.elapsed_ms()
            start, self._started_ms = self._started_ms or now, None
            self.record.add_turn("user", "user", frame.text.strip(), t_start_ms=start, t_end_ms=now)
        await self.push_frame(frame, direction)


class AssistantTranscriptCollector(FrameProcessor):
    def __init__(self, record: CallRecord, log: BotSpeechLog | None = None, **kwargs):
        super().__init__(**kwargs)
        self.record = record
        self.log = log
        self._turn: tuple[int, int] | None = None
        self._parts: list[str] = []
        self._source: Literal["llm", "system"] = "llm"

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, TTSStartedFrame):
                self._open()
            elif isinstance(frame, TTSTextFrame):
                self._open()
                self._parts.append(frame.text.strip())
                self._source = "llm" if frame.append_to_context else "system"
                if self.log is not None:
                    self.log.speaking(" ".join(self._parts))
            elif isinstance(frame, TTSStoppedFrame):
                self._close(interrupted=False)
            elif isinstance(frame, InterruptionFrame):
                self._close(interrupted=True)
        await self.push_frame(frame, direction)

    def _open(self) -> None:
        if self._turn is None:
            self._turn = (self.record.next_turn_seq(), self.record.elapsed_ms())

    def _close(self, *, interrupted: bool) -> None:
        if self._turn is None:
            return
        (seq, start), text = self._turn, " ".join(part for part in self._parts if part)
        if self.log is not None:
            self.log.add(text, start, self.record.elapsed_ms())
            self.log.speaking("")
        self.record.add_turn(
            "assistant",
            self._source,
            text,
            interrupted=interrupted,
            t_start_ms=start,
            t_end_ms=self.record.elapsed_ms(),
            seq=seq,
        )
        self._turn, self._parts, self._source = None, [], "llm"


class CallMetrics(FrameProcessor):
    def __init__(self, *, stt: Sequence[str], llm: Sequence[str], tts: Sequence[str], **kwargs):
        super().__init__(**kwargs)
        kinds = {"stt_final": stt, "llm_ttft": llm, "tts_ttfb": tts}
        self._services = {name: key for key, names in kinds.items() for name in names}
        self.ttfb: dict[str, list[float]] = {"stt_final": [], "llm_ttft": [], "tts_ttfb": []}
        self.usage: dict[str, float] = {}

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, MetricsFrame):
            for data in frame.data:
                self._collect(data)
        await self.push_frame(frame, direction)

    def _add(self, key: str, value: float) -> None:
        self.usage[key] = self.usage.get(key, 0) + value

    def _collect(self, data: MetricsData) -> None:
        if isinstance(data, TTFBMetricsData) and data.value > 0 and data.processor in self._services:
            self.ttfb[self._services[data.processor]].append(data.value)
        elif isinstance(data, LLMUsageMetricsData):
            usage = data.value
            self._add("llm_input_tokens", usage.prompt_tokens)
            self._add("llm_output_tokens", usage.completion_tokens)
            self._add("llm_cache_read_input_tokens", usage.cache_read_input_tokens or 0)
            self._add("llm_cache_creation_input_tokens", usage.cache_creation_input_tokens or 0)
        elif isinstance(data, TTSUsageMetricsData):
            self._add("tts_characters", data.value)
        elif isinstance(data, STTUsageMetricsData):
            self._add("stt_seconds", data.value.audio_seconds)


class ContextInitialProbe(FrameProcessor):
    def __init__(self, record: CallRecord, **kwargs):
        super().__init__(**kwargs)
        self.record = record
        self.system: str | None = None
        self.done = False

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMUpdateSettingsFrame) and frame.delta is not None:
            if is_given(system := frame.delta.system_instruction) and isinstance(system, str):
                self.system = system
        elif isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM and not self.done:
            self.done = True
            context, tools = frame.context, frame.context.tools
            self.record.add_event(
                "llm.context_initial",
                {
                    "system": self.system,
                    "messages": [dict(message) for message in context.get_messages() if isinstance(message, dict)],
                    "tools": [tool.to_default_dict() for tool in tools.standard_tools]
                    if isinstance(tools, ToolsSchema)
                    else [],
                },
            )
        await self.push_frame(frame, direction)


class TTFTWatchdogIn(FrameProcessor):
    def __init__(self, watchdog: "TTFTWatchdog", **kwargs):
        super().__init__(**kwargs)
        self.watchdog = watchdog

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        watchdog = self.watchdog
        if isinstance(frame, ErrorFrame) and watchdog.owns(frame):
            await watchdog.on_llm_error(frame)
            return
        if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
            await watchdog.arm(frame)
        elif isinstance(frame, (InterruptionFrame, EagerEndOfTurnCancelFrame)):
            await watchdog.disarm()
        elif isinstance(frame, UserStoppedSpeakingFrame) and watchdog.held:
            watchdog.start_held()
        await self.push_frame(frame, direction)


class TTFTWatchdogOut(FrameProcessor):
    def __init__(self, watchdog: "TTFTWatchdog", **kwargs):
        super().__init__(enable_direct_mode=True, **kwargs)
        self.watchdog = watchdog

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        watchdog = self.watchdog
        if direction == FrameDirection.DOWNSTREAM:
            if watchdog.dropping:
                if isinstance(frame, LLM_OUTPUT):
                    return
                if isinstance(frame, LLMFullResponseStartFrame):
                    watchdog.dropping = False
            if isinstance(frame, FIRST_TOKENS):
                await watchdog.first_token()
        elif isinstance(frame, LLMContextFrame):
            await watchdog.arm(frame)
        await self.push_frame(frame, direction)


class TTFTWatchdog:
    def __init__(
        self,
        *,
        switcher: Any,
        threshold_s: float,
        record: CallRecord,
        play_filler: Callable[[], Awaitable[None]],
        degrade: Callable[[str], Awaitable[None]],
    ):
        self.switcher = switcher
        self.primary: Any = switcher.services[0]
        self.fallback: Any = switcher.services[1] if len(switcher.services) > 1 else None
        self.threshold_s = threshold_s
        self.record = record
        self.play_filler = play_filler
        self.degrade = degrade
        self.dropping = False
        self.fallbacks = 0
        self.failovers = 0
        self.switches = 0
        self._in = TTFTWatchdogIn(self)
        self._out = TTFTWatchdogOut(self)
        self._context: LLMContextFrame | None = None
        self._member: Any = None
        self._armed_at = 0.0
        self._timer: asyncio.Task | None = None
        self._switched: dict[str, Any] | None = None
        self.held = False

    def before(self) -> FrameProcessor:
        return self._in

    def after(self) -> FrameProcessor:
        return self._out

    @property
    def pending(self) -> bool:
        return self._member is not None or self._switched is not None

    def owns(self, frame: ErrorFrame) -> bool:
        return frame.processor is self.switcher or frame.processor in self.switcher.services

    async def arm(self, frame: LLMContextFrame) -> None:
        await self.disarm()
        self._context = LLMContextFrame(frame.context)
        if self.primary.is_usable and self.switcher.strategy.active_service is not self.primary:
            await self._in.push_frame(ManuallySwitchServiceFrame(service=self.primary))
        member = self.primary if self.primary.is_usable else self.switcher.strategy.active_service
        if frame.speculation:
            self._member, self.held = member, True
        else:
            self._watch(member)

    def start_held(self) -> None:
        self.held = False
        self._watch(self._member)

    def _watch(self, member: Any) -> None:
        self._member, self._armed_at = member, time.monotonic()
        self._timer = self._in.create_task(self._expire(member))

    async def _expire(self, member: Any) -> None:
        await asyncio.sleep(self.threshold_s)
        self._timer = None
        which = "llm" if member is self.primary else "llm fallback"
        await self._miss(member, "slow", f"{which} gave no first token in {self.threshold_s} s")

    async def disarm(self) -> None:
        if self._timer is not None:
            timer, self._timer = self._timer, None
            await self._in.cancel_task(timer)
        self._member, self.held = None, False
        if self._switched is not None:
            self._resolve(None)

    async def first_token(self) -> None:
        if self._member is None:
            return
        if self._switched is not None:
            self._resolve(self._ms_since(self._armed_at))
        await self.disarm()

    async def on_llm_error(self, frame: ErrorFrame) -> None:
        if self._member is not None:
            await self._miss(self._member, "error", frame.error)
        elif self._switched is None:
            await self.degrade(frame.error)

    async def on_llm_timeout(self, member: Any, message: str) -> None:
        if member is self._member:
            await self._miss(member, "timeout", message)
        elif self._switched is None:
            await self.degrade(message)

    async def _miss(self, member: Any, cause: str, message: str) -> None:
        if member is not self._member:
            return
        if self._switched is not None or member is not self.primary or not self._fallback_usable():
            await self.disarm()
            self.dropping = True
            await member.abandon_inference()
            await self.degrade(message)
            return
        await self._switch(cause)

    def _fallback_usable(self) -> bool:
        return self.fallback is not None and self.fallback.is_usable

    async def _switch(self, cause: str) -> None:
        assert self._context is not None
        primary, fallback = self.primary._settings.model, self.fallback._settings.model
        self.switches += 1
        self._switched = {
            "cause": cause,
            "primary": primary,
            "fallback": fallback,
            "waited_ms": self._ms_since(self._armed_at),
        }
        self._member, self.dropping = None, True
        if self._timer is not None:
            timer, self._timer = self._timer, None
            await self._in.cancel_task(timer)
        if not self.primary.is_usable:
            self.record.add_event("provider_failover", {"from": primary, "to": fallback})
            self.failovers += 1
        await self.primary.abandon_inference()
        await self.play_filler()
        if self._switched is None:
            self.dropping = False
            return
        await self._in.push_frame(ManuallySwitchServiceFrame(service=self.fallback))
        self._watch(self.fallback)
        await self._in.push_frame(self._context)

    def _resolve(self, fallback_ttft_ms: int | None) -> None:
        assert self._switched is not None
        payload, self._switched = self._switched | {"fallback_ttft_ms": fallback_ttft_ms}, None
        self.record.add_event("ttft_fallback", payload)
        self.fallbacks += 1
        self.failovers += 1

    @staticmethod
    def _ms_since(at: float) -> int:
        return round((time.monotonic() - at) * 1000)


TAG = re.compile(r"</?([A-Za-z_][\w:.-]*)[^<>]*?(/?)>")
TAG_START = re.compile(r"</?[A-Za-z_]")
WORD = re.compile(r"\w+")
TRIGGER = re.compile(r"[<{]|\b\w")
Verdict = Literal["wait", "speak", "drop", "open"]


class SpokenTextGuard(FrameProcessor):
    def __init__(self, *, record: CallRecord, tool_names: Sequence[str], model: Callable[[], str], **kwargs):
        super().__init__(**kwargs)
        self.record = record
        self.tool_names = tuple(tool_names)
        self.model = model
        self._call = re.compile(rf"(?:{'|'.join(map(re.escape, self.tool_names))})\s*\(")
        self._held = ""
        self._closing: str | None = None
        self._dropped = ""
        self.closed = False

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMTextFrame) and direction == FrameDirection.DOWNSTREAM:
            if self.closed:
                return
            self._held += frame.text
            await self._scan(final=False)
            return
        if isinstance(frame, LLMFullResponseEndFrame):
            await self._scan(final=True)
        elif isinstance(frame, InterruptionFrame):
            self._held, self._closing, self._dropped = "", None, ""
        await self.push_frame(frame, direction)

    async def _scan(self, *, final: bool) -> None:
        spoken = ""
        while self._held:
            if self._closing is not None:
                end = self._held.find(f"</{self._closing}>")
                if end < 0 and not final:
                    break
                stop = len(self._held) if end < 0 else end + len(self._closing) + 3
                self._drop(self._held[:stop], done=True)
                self._held, self._closing = self._held[stop:], None
                continue
            start = self._trigger()
            if start is None:
                spoken, self._held = spoken + self._held, ""
                break
            spoken, self._held = spoken + self._held[:start], self._held[start:]
            verdict, size = self._decide(final)
            if verdict == "wait":
                break
            if verdict == "speak":
                spoken += self._held[:size]
            else:
                self._drop(self._held[:size], done=verdict == "drop")
                if verdict == "open":
                    match = TAG.match(self._held)
                    assert match is not None
                    self._closing = match.group(1)
            self._held = self._held[size:]
        if final and self._closing is not None:
            self._closing = None
            self._drop("", done=True)
        if spoken:
            await self.push_frame(LLMTextFrame(spoken))

    def _trigger(self) -> int | None:
        for match in TRIGGER.finditer(self._held):
            rest = self._held[match.start() :]
            if rest[0] in "<{" or rest.startswith(self.tool_names):
                return match.start()
            if WORD.fullmatch(rest) and any(name.startswith(rest) for name in self.tool_names):
                return match.start()
        return None

    def _decide(self, final: bool) -> tuple[Verdict, int]:
        held = self._held
        if held[0] == "<":
            if match := TAG.match(held):
                closed = held[1] == "/" or match.group(2) == "/"
                return ("drop" if closed else "open"), match.end()
            unfinished = TAG_START.match(held) is not None and ">" not in held
            if not final and (held in ("<", "</") or unfinished):
                return "wait", 0
            return ("drop", len(held)) if unfinished else ("speak", 1)
        if held[0] == "{":
            depth = 0
            for index, char in enumerate(held):
                depth += {"{": 1, "}": -1}.get(char, 0)
                if depth == 0:
                    return ("drop" if is_tool_json(held[: index + 1]) else "speak"), index + 1
            return ("speak", len(held)) if final else ("wait", 0)
        if match := self._call.match(held):
            close = held.find(")", match.end())
            if close >= 0:
                return "drop", close + 1
            return ("drop", len(held)) if final else ("wait", 0)
        word = WORD.match(held)
        size = word.end() if word else 1
        if not final and not held[size:].strip() and any(name.startswith(held[:size]) for name in self.tool_names):
            return "wait", 0
        return "speak", size

    def _drop(self, text: str, *, done: bool) -> None:
        self._dropped += text
        if done and self._dropped:
            self.record.add_event("tool_text_suppressed", {"model": self.model(), "text": self._dropped})
            self._dropped = ""


def is_tool_json(text: str) -> bool:
    try:
        value = json.loads(text)
    except ValueError:
        return False
    return isinstance(value, dict) and ("name" in value or "tool" in value)


@dataclass(frozen=True)
class TurnTiming:
    latency_ms: int
    ended_by: str
    speech_end_to_final_ms: int | None
    fallback: bool


class TurnTimer(BaseObserver):
    def __init__(self, *, record: CallRecord | None = None, switches: Callable[[], int] = lambda: 0):
        super().__init__(observe_every_push=False)
        self.record = record
        self.switches = switches
        self.latencies_ms: list[int] = []
        self.timings: list[TurnTiming] = []
        self._stopped_at: float | None = None
        self._switches_at_stop = 0
        self._ended_by = "unknown"
        self._final_ms: int | None = None

    def watch(self, aggregator: LLMUserAggregator) -> None:
        @aggregator.event_handler("on_user_turn_stopped")
        async def on_user_turn_stopped(_, strategy: object | None, message: object) -> None:
            self._ended_by = "stop_timeout" if strategy is None else type(strategy).__name__

    def final_latency(self, ms: int) -> None:
        self._final_ms = ms

    async def on_push_frame(self, data: FramePushed):
        frame = data.frame
        if isinstance(frame, USER_STARTS):
            if self._stopped_at is not None:
                self._ended_by, self._final_ms = "unknown", None
            self._stopped_at = None
        elif isinstance(frame, USER_STOPS) and self._stopped_at is None:
            self._stopped_at, self._switches_at_stop = time.monotonic(), self.switches()
        elif isinstance(frame, BotStartedSpeakingFrame) and self._stopped_at is not None:
            latency_ms = round((time.monotonic() - self._stopped_at) * 1000)
            fallback = self.switches() > self._switches_at_stop
            timing = TurnTiming(latency_ms, self._ended_by, self._final_ms, fallback)
            self.latencies_ms.append(latency_ms)
            self.timings.append(timing)
            if self.record is not None:
                self.record.add_event("turn_timing", asdict(timing))
            self._stopped_at, self._ended_by, self._final_ms = None, "unknown", None


class UserStopWatch(BaseObserver):
    def __init__(self, source: FrameProcessor):
        super().__init__()
        self.source = source
        self.stopped = asyncio.Event()

    async def on_push_frame(self, data: FramePushed):
        if isinstance(data.frame, UserStoppedSpeakingFrame) and data.source is self.source:
            self.stopped.set()


def percentile(values: Sequence[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(p / 100 * len(ordered)), 1) - 1]


def metrics_summary(metrics: CallMetrics, timer: TurnTimer) -> tuple[dict[str, int], dict[str, int]]:
    latency: dict[str, int] = {}
    series = {"turn": [ms / 1000 for ms in timer.latencies_ms], **metrics.ttfb}
    for key, values in series.items():
        for p in (50, 95):
            if (value := percentile(values, p)) is not None:
                latency[f"{key}_p{p}"] = round(value * 1000)
    finals = [timing.speech_end_to_final_ms for timing in timer.timings if timing.speech_end_to_final_ms is not None]
    for p in (50, 95):
        if (value := percentile(finals, p)) is not None:
            latency[f"speech_end_to_final_p{p}"] = round(value)
    if timer.timings:
        latency["stop_timeout_turns"] = sum(timing.ended_by == "stop_timeout" for timing in timer.timings)
    usage = {key: round(value) for key, value in metrics.usage.items()}
    return latency, usage
