from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from kahiye.contracts.common import Contract, FixedTextKey, omit_none


class Vad(Contract):
    analyzer: Literal["silero"]
    confidence: float = Field(gt=0, le=1)
    start_secs: float = Field(gt=0)
    stop_secs: float = Field(gt=0)
    min_volume: float = Field(ge=0, le=1)


class SttTurn(Contract):
    sarvam_endpointing: Literal["manual", "vad"]
    stream_type: Literal["fast"] | None = None
    silence_duration_ms: int | None = Field(default=None, gt=0)
    sample_rate: Literal[8000, 16000] | None = Field(default=None, exclude_if=omit_none)
    threshold: float | None = Field(default=None, gt=0, le=1, exclude_if=omit_none)
    min_speech_duration_ms: int | None = Field(default=None, gt=0, exclude_if=omit_none)
    prefix_padding_ms: int | None = Field(default=None, ge=0, exclude_if=omit_none)


class TtsTurn(Contract):
    min_buffer_size: int | None = Field(default=None, ge=1, exclude_if=omit_none)
    text_aggregation: Literal["sentence", "token"] | None = Field(default=None, exclude_if=omit_none)
    interrupt_first: bool | None = Field(default=None, exclude_if=omit_none)

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if all(getattr(self, name) is None for name in type(self).model_fields):
            raise ValueError("tts must set at least one field")
        return self


class Reply(Contract):
    short_first_sentence: bool


class MinWordsStart(Contract):
    type: Literal["min_words"]
    from_: Literal["barge_in"] = Field(alias="from")
    use_interim: bool
    ignore: Literal["backchannels"] | None = Field(default=None, exclude_if=omit_none)


class VadMinSpeechStart(Contract):
    type: Literal["vad_min_speech"]
    from_: Literal["barge_in"] = Field(alias="from")


StartStrategy = Annotated[MinWordsStart | VadMinSpeechStart, Field(discriminator="type")]


class SpeechTimeoutStop(Contract):
    type: Literal["speech_timeout"]
    seconds: float = Field(gt=0)


class ExternalStop(Contract):
    type: Literal["external"]
    timeout_s: float = Field(gt=0)


class SmartTurnStop(Contract):
    type: Literal["smart_turn"]
    fallback_timeout_s: float = Field(gt=0)


class EagerExternalStop(Contract):
    type: Literal["eager_external"]
    timeout_s: float = Field(gt=0)
    speculation_timeout_s: float = Field(gt=0)


StopStrategy = Annotated[
    SpeechTimeoutStop | ExternalStop | SmartTurnStop | EagerExternalStop, Field(discriminator="type")
]


class UserTurnStrategies(Contract):
    start: list[StartStrategy] = Field(min_length=1)
    stop: list[StopStrategy] = Field(min_length=1)


class BargeIn(Contract):
    enabled: bool
    min_speech_s: float = Field(gt=0)
    min_words: int = Field(ge=1)
    non_interruptible: list[FixedTextKey]
    clear_during_non_interruptible: bool | None = Field(default=None, exclude_if=omit_none)


class Silence(Contract):
    probe_after_s: int = Field(gt=0)
    max_probes: int = Field(ge=0)
    idle_timeout_s: int = Field(gt=0)


class MaxDuration(Contract):
    wrap_up_before_end_s: int = Field(ge=0)


class OutboundOpener(Contract):
    mode: Literal["agent_first", "wait_for_user"]
    wait_s: float = Field(ge=0)


class TurnProfile(Contract):
    name: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(\+override)?$")]
    version: int = Field(ge=1)
    vad: Vad
    stt: SttTurn
    user_turn_strategies: UserTurnStrategies
    barge_in: BargeIn
    silence: Silence
    max_duration: MaxDuration
    outbound_opener: OutboundOpener
    tts: TtsTurn | None = Field(default=None, exclude_if=omit_none)
    reply: Reply | None = Field(default=None, exclude_if=omit_none)

    @model_validator(mode="after")
    def _check(self) -> Self:
        eager = any(stop.type == "eager_external" for stop in self.user_turn_strategies.stop)
        if eager and self.stt.sarvam_endpointing != "vad":
            raise ValueError("eager_external needs Sarvam's server endpointing (stt.sarvam_endpointing vad)")
        return self
