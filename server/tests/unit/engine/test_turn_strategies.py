import time

from compile_fixtures import profile
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InterimTranscriptionFrame,
    UserStartedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams
from pipecat.tests.utils import SleepFrame, run_test
from pipecat.turns.user_start import (
    BaseUserTurnStartStrategy,
    MinWordsUserTurnStartStrategy,
    VADUserTurnStartStrategy,
)
from pipecat.turns.user_stop import (
    EagerUserTurnStopStrategy,
    ExternalUserTurnStopStrategy,
    NormalizedMatch,
    SpeechTimeoutUserTurnStopStrategy,
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat_strict import PIPECAT_STRICT

from kahiye.contracts.turn_profile import EagerExternalStop
from kahiye.engine.pipeline import (
    NO_BARGE_IN_WORDS,
    BackchannelMinWordsUserTurnStartStrategy,
    DegradedMute,
    VADMinSpeechUserTurnStartStrategy,
    stop_strategies,
    user_params,
)

pytestmark = PIPECAT_STRICT
IGNORE = frozenset({"haan", "ji", "हाँ"})


def strategies(params: LLMUserAggregatorParams) -> UserTurnStrategies:
    assert params.user_turn_strategies is not None
    return params.user_turn_strategies


def test_user_aggregator_strategies_equal_the_profile():
    mute = DegradedMute()
    params = user_params(profile("pstn_c"), mute)
    start, stop = strategies(params).start or [], strategies(params).stop or []
    assert [type(strategy) for strategy in start] == [MinWordsUserTurnStartStrategy, VADMinSpeechUserTurnStartStrategy]
    min_words, vad_min_speech = start
    assert isinstance(min_words, MinWordsUserTurnStartStrategy)
    assert isinstance(vad_min_speech, VADMinSpeechUserTurnStartStrategy)
    assert (min_words._min_words, min_words._use_interim) == (2, True)
    assert (vad_min_speech.min_speech_s, vad_min_speech.while_bot_speaks) == (0.5, True)
    assert not any(isinstance(strategy, VADUserTurnStartStrategy) for strategy in start)
    [external] = stop
    assert isinstance(external, ExternalUserTurnStopStrategy) and external._timeout == 0.2
    assert isinstance(params.vad_analyzer, SileroVADAnalyzer)
    vad = params.vad_analyzer.params
    assert (vad.confidence, vad.start_secs, vad.stop_secs, vad.min_volume) == (0.7, 0.4, 0.2, 0.0)
    assert params.user_mute_strategies == [mute] and params.empty_user_turn is None
    assert (params.user_turn_stop_timeout, params.user_idle_timeout) == (5.0, 0)


def test_eager_external_compiles_to_the_eager_stop_strategy():
    [strategy] = stop_strategies(EagerExternalStop(type="eager_external", timeout_s=0.2, speculation_timeout_s=2.0))
    assert type(strategy) is EagerUserTurnStopStrategy
    assert type(strategy.match_policy) is NormalizedMatch
    assert (strategy._timeout, strategy._speculation_timeout) == (0.2, 2.0)


def test_disabled_barge_in_needs_ten_thousand_words():
    pstn_c = profile("pstn_c")
    disabled = pstn_c.model_copy(update={"barge_in": pstn_c.barge_in.model_copy(update={"enabled": False})})
    min_words, vad_min_speech = strategies(user_params(disabled, DegradedMute())).start or []
    assert isinstance(min_words, MinWordsUserTurnStartStrategy) and min_words._min_words == NO_BARGE_IN_WORDS == 10_000
    assert isinstance(vad_min_speech, VADMinSpeechUserTurnStartStrategy) and not vad_min_speech.while_bot_speaks


def test_pstn_a_and_pstn_b_stop_strategies_build():
    smart_turn, fallback = strategies(user_params(profile("pstn_a"), DegradedMute())).stop or []
    assert isinstance(smart_turn, TurnAnalyzerUserTurnStopStrategy)
    assert isinstance(fallback, SpeechTimeoutUserTurnStopStrategy) and fallback._user_speech_timeout == 1.0
    [timeout] = strategies(user_params(profile("pstn_b"), DegradedMute())).stop or []
    assert isinstance(timeout, SpeechTimeoutUserTurnStopStrategy) and timeout._user_speech_timeout == 0.6


async def turn_starts(
    frames: list, *, while_bot_speaks: bool = True, start: BaseUserTurnStartStrategy | None = None
) -> list[float]:
    start = start or VADMinSpeechUserTurnStartStrategy(min_speech_s=0.5, while_bot_speaks=while_bot_speaks)
    params = LLMUserAggregatorParams(
        user_turn_strategies=UserTurnStrategies(start=[start], stop=[ExternalUserTurnStopStrategy(timeout=0.2)]),
        empty_user_turn=None,
    )
    aggregator = LLMContextAggregatorPair(LLMContext(), user_params=params).user()
    began, starts = time.monotonic(), []

    @aggregator.event_handler("on_user_turn_started")
    async def on_started(_, strategy) -> None:
        starts.append(round(time.monotonic() - began, 1))

    down, _ = await run_test(aggregator, frames_to_send=frames)
    assert len([frame for frame in down if isinstance(frame, UserStartedSpeakingFrame)]) == len(starts)
    return starts


async def test_vad_min_speech_fires_at_once_while_the_bot_is_silent():
    assert await turn_starts([VADUserStartedSpeakingFrame(), SleepFrame(0.1)]) == [0.0]


async def test_vad_min_speech_waits_min_speech_while_the_bot_speaks():
    frames = [BotStartedSpeakingFrame(), VADUserStartedSpeakingFrame(), SleepFrame(0.8)]
    assert await turn_starts(frames) == [0.5]


async def test_vad_min_speech_disarms_when_speech_stops_early():
    frames = [
        BotStartedSpeakingFrame(),
        VADUserStartedSpeakingFrame(),
        SleepFrame(0.3),
        VADUserStoppedSpeakingFrame(),
        SleepFrame(0.5),
        BotStoppedSpeakingFrame(),
    ]
    assert await turn_starts(frames) == []


async def test_vad_min_speech_never_fires_over_the_bot_with_barge_in_off():
    frames = [BotStartedSpeakingFrame(), VADUserStartedSpeakingFrame(), SleepFrame(0.8)]
    assert await turn_starts(frames, while_bot_speaks=False) == []


def backchannel_aware(min_words: int = 2) -> BackchannelMinWordsUserTurnStartStrategy:
    return BackchannelMinWordsUserTurnStartStrategy(min_words=min_words, use_interim=True, ignore_words=IGNORE)


def interim(text: str) -> InterimTranscriptionFrame:
    return InterimTranscriptionFrame(text, "", "")


def test_user_params_ignores_backchannels_only_when_the_profile_asks():
    pstn_c = profile("pstn_c")
    first, second = pstn_c.user_turn_strategies.start
    ignoring = pstn_c.model_copy(
        update={
            "user_turn_strategies": pstn_c.user_turn_strategies.model_copy(
                update={"start": [first.model_copy(update={"ignore": "backchannels"}), second]}
            )
        }
    )
    [plain, _] = strategies(user_params(pstn_c, DegradedMute(), ["haan"])).start or []
    assert type(plain) is MinWordsUserTurnStartStrategy
    [aware, _] = strategies(user_params(ignoring, DegradedMute(), ["हाँ", "OK"])).start or []
    assert isinstance(aware, BackchannelMinWordsUserTurnStartStrategy)
    assert (aware._min_words, aware._use_interim, aware.ignore_words) == (2, True, frozenset({"हाँ", "ok"}))


async def test_backchannels_do_not_count_toward_min_words_while_the_bot_speaks():
    backchannels = [BotStartedSpeakingFrame(), interim("haan ji"), interim("Haan, ji हाँ।"), SleepFrame(0.1)]
    assert await turn_starts(backchannels, start=backchannel_aware()) == []
    words = [BotStartedSpeakingFrame(), interim("haan ruko"), interim("haan ruko, ruko"), SleepFrame(0.1)]
    assert await turn_starts(words, start=backchannel_aware()) == [0.0]


async def test_any_word_starts_the_turn_while_the_bot_is_silent_under_the_lever():
    assert await turn_starts([interim("haan"), SleepFrame(0.1)], start=backchannel_aware()) == [0.0]
