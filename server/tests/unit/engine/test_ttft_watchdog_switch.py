import time
from types import SimpleNamespace
from typing import Any

from pipecat.frames.frames import Frame, LLMContextFrame, ManuallySwitchServiceFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat_strict import PIPECAT_STRICT

from kahiye.engine.processors import TTFTWatchdog
from kahiye.engine.record import CallRecord

pytestmark = PIPECAT_STRICT


class StubLLM:
    def __init__(self, model: str):
        self._settings = SimpleNamespace(model=model)
        self.is_usable = True
        self.abandoned = 0

    async def abandon_inference(self) -> None:
        self.abandoned += 1


async def degrade(reason: str) -> None:
    raise AssertionError(f"unexpected degrade: {reason}")


def watchdog(play_filler: Any) -> tuple[TTFTWatchdog, list[Frame]]:
    primary, fallback = StubLLM("claude-haiku-4-5"), StubLLM("claude-sonnet-5")
    switcher = SimpleNamespace(services=[primary, fallback], strategy=SimpleNamespace(active_service=primary))
    dog = TTFTWatchdog(
        switcher=switcher, threshold_s=3.5, record=CallRecord(started=0), play_filler=play_filler, degrade=degrade
    )
    pushed: list[Frame] = []

    async def push(frame: Frame, *args: Any) -> None:
        pushed.append(frame)

    dog._in.push_frame = push  # type: ignore[method-assign]
    dog._context = LLMContextFrame(LLMContext())
    dog._member, dog._armed_at = primary, time.monotonic()
    dog._watch = lambda member: setattr(dog, "_member", member)  # type: ignore[method-assign]
    return dog, pushed


async def test_an_interruption_during_the_filler_cancels_the_fallback_run():
    async def interrupted_filler() -> None:
        await dog.disarm()

    dog, pushed = watchdog(interrupted_filler)
    await dog._switch("slow")
    assert not [frame for frame in pushed if isinstance(frame, (ManuallySwitchServiceFrame, LLMContextFrame))]
    assert (dog.pending, dog.dropping) == (False, False)
    assert [(event.type, event.payload["fallback_ttft_ms"]) for event in dog.record.events] == [("ttft_fallback", None)]


async def test_without_an_interruption_the_fallback_reruns_the_context():
    async def filler() -> None:
        pass

    dog, pushed = watchdog(filler)
    await dog._switch("slow")
    assert [type(frame) for frame in pushed] == [ManuallySwitchServiceFrame, LLMContextFrame]
    assert (dog.pending, dog.dropping) == (True, True)
