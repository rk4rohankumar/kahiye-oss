import time
from collections.abc import Sequence

from compile_fixtures import bilingual_inputs, compile_inputs
from pipecat.frames.frames import Frame, InterimTranscriptionFrame, TranscriptionFrame
from pipecat.tests.utils import SleepFrame, run_test
from pipecat_strict import PIPECAT_STRICT

from kahiye.compiler import compile_call
from kahiye.engine.pipeline import phrase_sets
from kahiye.engine.processors import ECHO_WINDOW_S, BotSpeechLog, PhraseDetector
from kahiye.engine.record import CallRecord

pytestmark = PIPECAT_STRICT
SETS = {"opt_out": ["call mat karo", "कॉल मत करो"], "decline_recording": ["recording mat"]}


def final(text: str) -> TranscriptionFrame:
    return TranscriptionFrame(text, "", "2026-10-11T10:00:00Z", finalized=True)


class Matches:
    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []

    async def __call__(self, name: str, phrase: str) -> None:
        self.seen.append((name, phrase))


async def detect(frames: list, log: BotSpeechLog | None = None) -> tuple[Matches, CallRecord, Sequence[Frame]]:
    record, matches = CallRecord(started=time.monotonic()), Matches()
    detector = PhraseDetector(SETS, ["hi-IN"], log or BotSpeechLog(), matches, record)
    down, _ = await run_test(detector, frames_to_send=[*frames, SleepFrame(0.1)])
    return matches, record, down


def payloads(record: CallRecord, kind: str) -> list[dict]:
    return [event.payload for event in record.events if event.type == kind]


async def test_detector_fires_on_final_transcripts_only():
    interim = InterimTranscriptionFrame("mujhe call mat karo", "", "2026-10-11T10:00:00Z")
    matches, record, down = await detect([interim, final("mujhe call mat karo")])
    assert matches.seen == [("opt_out", "call mat karo")]
    assert payloads(record, "phrase_detected") == [{"set": "opt_out", "phrase": "call mat karo"}]
    assert [type(frame) for frame in down if isinstance(frame, InterimTranscriptionFrame | TranscriptionFrame)] == [
        InterimTranscriptionFrame,
        TranscriptionFrame,
    ]


async def test_one_trigger_per_set_per_call():
    matches, _, _ = await detect(
        [final("call mat karo"), final("कॉल मत करो भाई"), final("recording mat karo"), final("recording mat")]
    )
    assert matches.seen == [("opt_out", "call mat karo"), ("decline_recording", "recording mat")]


async def test_code_mixed_final_transcript_fires_the_devanagari_phrase():
    matches, record, _ = await detect([final("मुझे call मत करो।")])
    assert matches.seen == [("opt_out", "कॉल मत करो")]
    assert payloads(record, "phrase_detected") == [{"set": "opt_out", "phrase": "कॉल मत करो"}]


async def test_echo_within_the_window_is_suppressed_and_logged():
    log = BotSpeechLog()
    log.add("aap kehte hain call mat karo, to theek hai", 0, 10_000_000)
    matches, record, _ = await detect([final("call mat karo")], log)
    assert matches.seen == [] and payloads(record, "phrase_detected") == []
    assert payloads(record, "phrase_echo_suppressed") == [{"set": "opt_out", "phrase": "call mat karo"}]


async def test_the_same_phrase_outside_the_window_fires():
    assert ECHO_WINDOW_S == 1.4
    log = BotSpeechLog()
    log.add("aap kehte hain call mat karo", -5000, -1500)
    matches, record, _ = await detect([final("call mat karo")], log)
    assert matches.seen == [("opt_out", "call mat karo")]
    assert payloads(record, "phrase_echo_suppressed") == []


async def test_a_bot_line_still_being_spoken_is_an_echo_source():
    log = BotSpeechLog()
    log.speaking("recording mat karo agar aap")
    matches, record, _ = await detect([final("recording mat")], log)
    assert matches.seen == [] and payloads(record, "phrase_echo_suppressed") == [
        {"set": "decline_recording", "phrase": "recording mat"}
    ]


def test_phrase_union_over_allowed_locales():
    english = compile_call(bilingual_inputs(languages={"default": "en-IN", "allowed": ["en-IN", "hi-IN"]}))
    assert english.language.pinned == "en-IN"
    sets = phrase_sets(english)
    assert "call mat karo" in sets["opt_out"] and "don't call me" in sets["opt_out"]
    assert "recording mat" in sets["decline_recording"] and "escalation" not in sets
    hindi = phrase_sets(compile_call(compile_inputs(recording_default="off")))
    assert set(hindi) == {"opt_out"} and "don't call me" not in hindi["opt_out"]


async def test_a_code_mixed_bot_line_is_an_echo_source_under_any_allowed_locale():
    log = BotSpeechLog()
    log.speaking("theek hai, main aapko call मत करो wali list mein nahi daalungi")
    record, matches = CallRecord(started=time.monotonic()), Matches()
    detector = PhraseDetector(SETS, ["en-IN", "hi-IN"], log, matches, record)
    await run_test(detector, frames_to_send=[final("कॉल मत करो"), SleepFrame(0.1)])
    assert matches.seen == [] and payloads(record, "phrase_echo_suppressed") == [
        {"set": "opt_out", "phrase": "कॉल मत करो"}
    ]
