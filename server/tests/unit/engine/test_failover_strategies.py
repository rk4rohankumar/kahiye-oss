import pytest
from call_driver import Driven, drive
from compile_fixtures import compile_inputs, profile
from pipecat.frames.frames import ManuallySwitchServiceFrame, STTMetadataFrame
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.pipeline.service_switcher import ServiceSwitcher
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.services.deepgram.flux.stt import DeepgramFluxSTTService
from pipecat.turns.user_start import MinWordsUserTurnStartStrategy, VADUserTurnStartStrategy
from pipecat.turns.user_stop import BaseUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat_strict import PIPECAT_STRICT

from kahiye.compiler import compile_call
from kahiye.contracts import CompiledCall, TurnProfile
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeSTT
from kahiye.engine.pipeline import (
    BackchannelMinWordsUserTurnStartStrategy,
    VADMinSpeechUserTurnStartStrategy,
    stop_strategies,
)

pytestmark = PIPECAT_STRICT
EAGER_STOP = {"type": "eager_external", "timeout_s": 0.2, "speculation_timeout_s": 2.0}


def variant(name: str) -> TurnProfile:
    config = profile(name.removesuffix("_eager").removesuffix("_backchannel")).model_dump(
        by_alias=True, exclude_none=True
    )
    if name.endswith("_eager"):
        config["user_turn_strategies"]["stop"] = [EAGER_STOP]
    if name.endswith("_backchannel"):
        config["user_turn_strategies"]["start"][0]["ignore"] = "backchannels"
    return TurnProfile.model_validate(config)


async def offline() -> None:
    pass


class FluxBackup(FakeProviders):
    def stt_members(self, compiled: CompiledCall) -> list[FrameProcessor]:
        flux = DeepgramFluxSTTService(
            api_key="test", settings=DeepgramFluxSTTService.Settings(model="flux-general-multi")
        )
        flux._connect = offline
        flux._disconnect = offline
        primary = FakeSTT(transcripts=[], silence_ms=500, language=compiled.language.pinned)
        return [primary, flux]


class FluxMetadata(BaseObserver):
    def __init__(self) -> None:
        super().__init__()
        self.reached: list[STTMetadataFrame] = []

    async def on_push_frame(self, data: FramePushed):
        frame = data.frame
        if isinstance(data.destination, LLMUserAggregator) and isinstance(frame, STTMetadataFrame):
            self.reached.append(frame)


def timeouts(strategies: list[BaseUserTurnStopStrategy]) -> list[tuple[type, float | None]]:
    return [
        (type(strategy), getattr(strategy, "_timeout", getattr(strategy, "_user_speech_timeout", None)))
        for strategy in strategies
    ]


def assert_ours(strategies: UserTurnStrategies, compiled: CompiledCall) -> None:
    config = compiled.turn_profile.config
    start = strategies.start or []
    ignoring = config.user_turn_strategies.start[0].model_dump().get("ignore") == "backchannels"
    words = BackchannelMinWordsUserTurnStartStrategy if ignoring else MinWordsUserTurnStartStrategy
    assert [type(strategy) for strategy in start] == [words, VADMinSpeechUserTurnStartStrategy]
    min_words, vad_min_speech = start
    assert isinstance(min_words, MinWordsUserTurnStartStrategy)
    assert isinstance(vad_min_speech, VADMinSpeechUserTurnStartStrategy)
    assert (min_words._min_words, min_words._use_interim) == (config.barge_in.min_words, True)
    assert vad_min_speech.min_speech_s == config.barge_in.min_speech_s
    assert not any(isinstance(strategy, VADUserTurnStartStrategy) for strategy in start)
    expected = [strategy for entry in config.user_turn_strategies.stop for strategy in stop_strategies(entry)]
    assert timeouts(strategies.stop or []) == timeouts(expected)


@pytest.mark.parametrize("trigger", ["switch", "error"])
@pytest.mark.parametrize("name", ["pstn_a", "pstn_b", "pstn_c", "pstn_c_eager", "pstn_c_backchannel", "pstn_v1"])
async def test_effective_turn_strategies_survive_a_failover_to_flux(name, trigger):
    compiled = compile_call(compile_inputs(turn_profile=variant(name)))
    metadata = FluxMetadata()
    seen: dict[str, UserTurnStrategies] = {}

    def aggregator(driven: Driven) -> LLMUserAggregator:
        [user] = [p for p in driven.handle.pipeline.processors if isinstance(p, LLMUserAggregator)]
        return user

    def switcher(driven: Driven) -> ServiceSwitcher:
        [stt] = [p for p in driven.handle.pipeline.processors if type(p) is ServiceSwitcher][:1]
        return stt

    async def fail_over(driven: Driven) -> None:
        driven.handle.worker.add_observer(metadata)
        seen["before"] = aggregator(driven)._user_turn_controller.user_turn_strategies
        primary, flux = switcher(driven).services
        if trigger == "error":
            await primary.push_error("fault: primary down", force_treat_as_permanent=True)
        else:
            await driven.handle.worker.queue_frame(ManuallySwitchServiceFrame(service=flux))

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.8)
        seen["after"] = aggregator(driven)._user_turn_controller.user_turn_strategies
        assert isinstance(switcher(driven).strategy.active_service, DeepgramFluxSTTService)
        await driven.media.disconnect()

    await drive(compiled, FakeScript(), caller, on_connected=fail_over, providers=FluxBackup(FakeScript()))
    flux_metadata = [frame for frame in metadata.reached if frame.service_name.startswith("DeepgramFluxSTTService")]
    assert flux_metadata and all(frame.user_turn_strategies is not None for frame in flux_metadata)
    assert_ours(seen["before"], compiled)
    assert_ours(seen["after"], compiled)
    assert seen["after"] is seen["before"]
