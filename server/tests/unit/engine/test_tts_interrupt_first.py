import asyncio
import base64
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from pipecat.frames.frames import (
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSAudioRawFrame,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.services.tts_service import InterruptibleTTSService, TTSService
from pipecat.tests.utils import SleepFrame, run_test
from pipecat_strict import PIPECAT_STRICT
from sarvam_sim import send
from websockets.asyncio.server import ServerConnection, serve

from kahiye.engine.pipeline import KahiyeSarvamTTS

pytestmark = PIPECAT_STRICT
CHUNK = base64.b64encode(bytes(320)).decode()
HANDSHAKE_DELAY_S = 0.4


class InterruptionSeen(BaseObserver):
    def __init__(self, tts: KahiyeSarvamTTS) -> None:
        super().__init__()
        self.tts = tts
        self.at: float | None = None

    async def on_push_frame(self, data: FramePushed):
        if data.source is self.tts and isinstance(data.frame, InterruptionFrame) and self.at is None:
            self.at = time.monotonic()


@asynccontextmanager
async def bulbul(opened: list[float]) -> AsyncIterator[str]:
    async def delay_reconnects(connection, request) -> None:
        if opened:
            await asyncio.sleep(HANDSHAKE_DELAY_S)

    async def speak(socket: ServerConnection) -> None:
        opened.append(time.monotonic())
        async for message in socket:
            if json.loads(message).get("type") == "text":
                for _ in range(100):
                    await send(socket, {"type": "audio", "data": {"audio": CHUNK, "request_id": "r1"}})
                    await asyncio.sleep(0.02)

    async with serve(speak, "127.0.0.1", 0, process_request=delay_reconnects) as server:
        host, port = next(iter(server.sockets)).getsockname()[:2]
        yield f"ws://{host}:{port}/text-to-speech/ws"


async def interrupted(interrupt_first: bool) -> tuple[list, float, list[float]]:
    opened: list[float] = []
    async with bulbul(opened) as url:
        tts = KahiyeSarvamTTS(api_key="test", url=url, sample_rate=8000, interrupt_first=interrupt_first)
        seen = InterruptionSeen(tts)
        frames = [
            LLMFullResponseStartFrame(),
            LLMTextFrame("namaste ji."),
            LLMFullResponseEndFrame(),
            SleepFrame(0.4),
            InterruptionFrame(),
            SleepFrame(HANDSHAKE_DELAY_S + 0.4),
        ]
        down, _ = await run_test(tts, frames_to_send=frames, observers=[seen])
    assert seen.at is not None
    return list(down), seen.at, opened


def test_private_tts_interruption_hook_exists():
    assert SarvamTTSService.__mro__[1:3] == (InterruptibleTTSService, InterruptibleTTSService.__mro__[1])
    assert "_handle_interruption" in vars(InterruptibleTTSService) and "_handle_interruption" in vars(TTSService)
    tts = KahiyeSarvamTTS(api_key="test", sample_rate=8000, interrupt_first=True)
    assert (tts._tts_started, tts._bot_speaking) == (False, False)


async def test_interruption_reaches_the_transport_before_the_tts_reconnect():
    _, at, opened = await interrupted(True)
    assert len(opened) == 2 and at < opened[1] - HANDSHAKE_DELAY_S / 2
    _, at, opened = await interrupted(False)
    assert len(opened) == 2 and at > opened[1]


async def test_stale_audio_from_the_old_context_never_leaks():
    down, _, _ = await interrupted(True)
    cut = next(index for index, frame in enumerate(down) if isinstance(frame, InterruptionFrame))
    assert any(isinstance(frame, TTSAudioRawFrame) for frame in down[:cut])
    assert not any(isinstance(frame, TTSAudioRawFrame) for frame in down[cut:])
