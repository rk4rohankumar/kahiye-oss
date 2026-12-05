import json
from typing import Any

import anthropic
import pytest
from call_driver import START
from compile_fixtures import compile_inputs, profile
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.anthropic.llm import AnthropicLLMService
from pipecat.services.llm_service import LLMService
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.services.tts_service import TextAggregationMode
from pipecat.tests.utils import run_test
from pipecat_strict import PIPECAT_STRICT

import kahiye.engine.pipeline
from kahiye.compiler import compile_call
from kahiye.contracts import CompiledCall, TurnProfile
from kahiye.core.settings import Settings
from kahiye.engine.fakes import FakeProviders, FakeScript
from kahiye.engine.media import FakeMedia
from kahiye.engine.pipeline import (
    IN_RATE,
    LLM_TIMEOUT_S,
    OUT_RATE,
    STT_KEEPALIVE_INTERVAL_S,
    STT_KEEPALIVE_TIMEOUT_S,
    CallHooks,
    KahiyeAnthropicLLMService,
    KahiyeSarvamSTT,
    KahiyeSarvamTTS,
    LiveProviders,
    PipelineBuildError,
    build_call,
    in_rate,
    providers_for,
)
from kahiye.engine.record import CallRecord

pytestmark = PIPECAT_STRICT
SETTINGS = Settings.model_validate(
    {"env": "test", "sarvam_api_key": "sarvam-test-key", "anthropic_api_key": "anthropic-test-key"}
)
COMPILED = compile_call(compile_inputs())


def with_llm(compiled: CompiledCall, **params: object) -> CompiledCall:
    llm = compiled.providers.llm
    primary = llm.primary.model_copy(update=params)
    providers = compiled.providers.model_copy(update={"llm": llm.model_copy(update={"primary": primary})})
    return compiled.model_copy(update={"providers": providers})


def with_profile(**sections: dict[str, Any]) -> CompiledCall:
    base = profile("pstn_c").model_dump(by_alias=True, exclude_none=True)
    for name, fields in sections.items():
        base[name] = base.get(name, {}) | fields
    return compile_call(compile_inputs(turn_profile=TurnProfile.model_validate(base)))


async def built_worker(compiled: CompiledCall) -> Any:
    hooks = CallHooks(_noop, lambda reason: None, lambda: None, lambda: None, _ignore, _noop)
    media = await FakeMedia.create(START)
    return build_call(compiled, media, FakeProviders(FakeScript()), CallRecord(started=0), hooks).worker


class CreateRecorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.beta = self
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return _no_events()


async def _no_events():
    for event in ():
        yield event


async def sent_kwargs(llm: AnthropicLLMService) -> dict[str, Any]:
    recorder = CreateRecorder()
    llm._client = recorder
    context = LLMContext(messages=[{"role": "user", "content": "<call connected>"}])
    await run_test(llm, frames_to_send=[LLMContextFrame(context)])
    [kwargs] = recorder.calls
    return kwargs


@pytest.mark.parametrize(("declared", "expected"), [(None, 16000), (16000, 16000), (8000, 8000)])
async def test_stt_rate_equals_the_pipeline_input_rate_under_both_arms(declared, expected):
    compiled = with_profile(stt={"sample_rate": declared}) if declared else COMPILED
    assert in_rate(compiled.turn_profile.config) == expected
    stt = LiveProviders(SETTINGS).stt(compiled)
    worker = await built_worker(compiled)
    assert (stt._init_sample_rate, worker._params.audio_in_sample_rate) == (expected, expected)


async def test_an_stt_rate_without_the_pipeline_rate_cannot_be_built(monkeypatch):
    monkeypatch.setattr(kahiye.engine.pipeline, "IN_RATE", 8000)
    stt = LiveProviders(SETTINGS).stt(COMPILED)
    worker = await built_worker(COMPILED)
    assert (stt._init_sample_rate, worker._params.audio_in_sample_rate) == (8000, 8000)


def test_sarvam_lever_settings_reach_the_service():
    unset = LiveProviders(SETTINGS).stt(COMPILED)
    assert (unset._settings.threshold, unset._settings.min_speech_duration_ms, unset._prefix_padding_ms) == (
        None,
        None,
        None,
    )
    levers = {"threshold": 0.4, "min_speech_duration_ms": 120, "prefix_padding_ms": 200}
    stt = LiveProviders(SETTINGS).stt(with_profile(stt=levers))
    assert (stt._settings.threshold, stt._settings.min_speech_duration_ms, stt._prefix_padding_ms) == (0.4, 120, 200)
    assert (stt._settings.silence_duration_ms, stt._settings.stream_type) == (500, "fast")


def test_eager_is_off_unless_the_profile_asks():
    stt = LiveProviders(SETTINGS).stt(COMPILED)
    assert type(stt) is KahiyeSarvamSTT and stt.eager_end_of_turn_enabled is False
    eager = {"type": "eager_external", "timeout_s": 0.2, "speculation_timeout_s": 2.0}
    assert LiveProviders(SETTINGS).stt(with_profile(user_turn_strategies={"stop": [eager]})).eager_end_of_turn_enabled


def test_tts_lever_settings_reach_bulbul():
    unset = LiveProviders(SETTINGS).tts(COMPILED)
    assert (unset._settings.min_buffer_size, unset._text_aggregation_mode) == (50, TextAggregationMode.SENTENCE)
    assert type(unset) is KahiyeSarvamTTS and unset.interrupt_first is False
    levers = {"min_buffer_size": 20, "text_aggregation": "token", "interrupt_first": True}
    tts = LiveProviders(SETTINGS).tts(with_profile(tts=levers))
    assert (tts._settings.min_buffer_size, tts._text_aggregation_mode) == (20, TextAggregationMode.TOKEN)
    assert tts.interrupt_first is True
    settings = tts._settings
    assert (settings.model, settings.voice, settings.language, settings.pace) == ("bulbul:v3", "shreya", "hi-IN", 1.0)
    assert tts._init_sample_rate == OUT_RATE == 8000


def test_stt_settings_are_applied():
    stt = LiveProviders(SETTINGS).stt(COMPILED)
    assert isinstance(stt, SarvamRealtimeSTTService)
    settings = stt._settings
    assert (settings.model, settings.language_code, settings.mode) == ("saaras:v4", "hi-IN", "codemix")
    assert (stt._endpointing, settings.stream_type, settings.silence_duration_ms) == ("vad", "fast", 500)
    assert (stt._keepalive_timeout, stt._keepalive_interval) == (STT_KEEPALIVE_TIMEOUT_S, STT_KEEPALIVE_INTERVAL_S)
    assert (STT_KEEPALIVE_TIMEOUT_S, STT_KEEPALIVE_INTERVAL_S) == (10.0, 5.0)
    assert stt._init_sample_rate == IN_RATE == 16000
    assert settings.prompt is None
    prompted = COMPILED.providers.model_copy(
        update={"stt": COMPILED.providers.stt.model_copy(update={"prompt": "haan, ji"})}
    )
    assert (
        LiveProviders(SETTINGS).stt(COMPILED.model_copy(update={"providers": prompted}))._settings.prompt == "haan, ji"
    )


def test_tts_settings_are_applied():
    tts = LiveProviders(SETTINGS).tts(COMPILED)
    assert isinstance(tts, SarvamTTSService)
    settings = tts._settings
    assert (settings.model, settings.voice, settings.language, settings.pace) == ("bulbul:v3", "shreya", "hi-IN", 1.0)
    assert settings.temperature is None
    assert tts._init_sample_rate == OUT_RATE == 8000


def test_llm_settings_are_applied():
    llm, _ = LiveProviders(SETTINGS).llm_members(COMPILED)
    assert isinstance(llm, AnthropicLLMService)
    assert (llm._settings.model, llm._settings.max_tokens) == ("claude-haiku-4-5", 200)
    assert llm._retry_on_timeout is False
    assert (llm._client.timeout, llm._client.max_retries) == (LLM_TIMEOUT_S, 0) == (6.0, 0)
    assert llm._settings.temperature is anthropic.NOT_GIVEN
    warm, _ = LiveProviders(SETTINGS).llm_members(with_llm(COMPILED, temperature=0.3))
    assert warm._settings.temperature == 0.3


def test_every_llm_member_has_the_6_s_client_and_no_retries():
    members = LiveProviders(SETTINGS).llm_members(COMPILED)
    assert [member._settings.model for member in members] == ["claude-haiku-4-5", "claude-sonnet-5"]
    for member in members:
        assert type(member) is KahiyeAnthropicLLMService and member._retry_on_timeout is False
        assert isinstance(member._client, anthropic.AsyncAnthropic)
        assert (member._client.timeout, member._client.max_retries, member._settings.max_tokens) == (6.0, 0, 200)


@pytest.mark.parametrize(("mode", "thinking"), [("disabled", "disabled"), ("adaptive_low", "adaptive")])
async def test_sonnet_member_sends_explicit_thinking_low_effort_and_no_temperature(mode, thinking):
    _, sonnet = LiveProviders(SETTINGS).llm_members(compile_call(compile_inputs(sonnet5_live_thinking=mode)))
    kwargs = await sent_kwargs(sonnet)
    assert (kwargs["model"], kwargs["max_tokens"]) == ("claude-sonnet-5", 200)
    assert kwargs["thinking"] == {"type": thinking}
    assert kwargs["output_config"] == {"effort": "low"}
    assert "temperature" not in kwargs and "temperature" not in kwargs.get("extra_body", {})


async def test_every_llm_member_marks_its_prompt_for_caching():
    for member in LiveProviders(SETTINGS).llm_members(COMPILED):
        assert member._settings.enable_prompt_caching is True
        assert "cache_control" in json.dumps(await sent_kwargs(member), default=str)


async def test_haiku_member_sends_temperature_and_no_thinking_or_effort():
    haiku, _ = LiveProviders(SETTINGS).llm_members(with_llm(COMPILED, temperature=0.3))
    kwargs = await sent_kwargs(haiku)
    assert kwargs["model"] == "claude-haiku-4-5"
    assert kwargs["extra_body"] == {"temperature": 0.3}
    assert "thinking" not in kwargs and "output_config" not in kwargs


def test_missing_provider_key_is_a_build_error():
    bare = LiveProviders(Settings(env="test"))
    with pytest.raises(PipelineBuildError, match="missing settings: KAHIYE_SARVAM_API_KEY"):
        bare.stt(COMPILED)
    with pytest.raises(PipelineBuildError, match="missing settings: KAHIYE_ANTHROPIC_API_KEY"):
        bare.llm_members(COMPILED)


def test_provider_mode_chooses_the_factory():
    assert isinstance(providers_for(SETTINGS), LiveProviders)
    assert isinstance(providers_for(Settings(env="test", provider_mode="fake")), FakeProviders)


async def test_transport_and_serializer_settings():
    media = await FakeMedia.create(START)
    params = media.transport()._params
    assert (params.audio_in_enabled, params.audio_out_enabled, params.add_wav_header) == (True, True, False)
    assert params.serializer is media.serializer and media.serializer._params.auto_hang_up is False
    hooks = CallHooks(_noop, lambda reason: None, lambda: None, lambda: None, _ignore, _noop)
    handle = build_call(COMPILED, media, FakeProviders(FakeScript()), CallRecord(started=0), hooks)
    pipeline = handle.worker._params
    assert (pipeline.audio_in_sample_rate, pipeline.audio_out_sample_rate) == (IN_RATE, OUT_RATE)
    assert (pipeline.enable_metrics, pipeline.enable_usage_metrics) == (True, True)


async def _noop() -> None:
    pass


async def _ignore(message: str) -> None:
    pass


async def test_abandon_inference_uses_pipecats_private_interruption(monkeypatch):
    assert callable(LLMService._start_interruption) and callable(LLMService.stop_all_metrics)
    llm, _ = LiveProviders(SETTINGS).llm_members(COMPILED)
    calls: list[str] = []

    async def interruption() -> None:
        calls.append("_start_interruption")

    async def metrics() -> None:
        calls.append("stop_all_metrics")

    monkeypatch.setattr(llm, "_start_interruption", interruption)
    monkeypatch.setattr(llm, "stop_all_metrics", metrics)
    await llm.abandon_inference()
    assert calls == ["_start_interruption", "stop_all_metrics"]
