import asyncio
import base64
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from call_driver import Driven, clip, drive
from compile_fixtures import compile_inputs
from pipecat.processors.frame_processor import FrameProcessor
from pipecat_strict import PIPECAT_STRICT
from sarvam_sim import send
from websockets.asyncio.server import ServerConnection, serve

from kahiye.compiler import compile_call
from kahiye.contracts import CompiledCall
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeTurn
from kahiye.engine.pipeline import KahiyeSarvamTTS

pytestmark = PIPECAT_STRICT
COMPILED = compile_call(compile_inputs())
CHUNK = base64.b64encode(bytes(640)).decode()


@asynccontextmanager
async def bulbul(texts: list[str]) -> AsyncIterator[str]:
    async def speak(socket: ServerConnection) -> None:
        async for message in socket:
            msg = json.loads(message)
            if msg.get("type") == "text":
                texts.append(msg["data"]["text"])
                for _ in range(10):
                    await send(socket, {"type": "audio", "data": {"audio": CHUNK, "request_id": "r1"}})
                    await asyncio.sleep(0.02)
            elif msg.get("type") == "flush":
                await send(socket, {"type": "event", "data": {"event_type": "final", "request_id": "r1"}})

    async with serve(speak, "127.0.0.1", 0) as server:
        host, port = next(iter(server.sockets)).getsockname()[:2]
        yield f"ws://{host}:{port}/text-to-speech/ws"


class SarvamTTSProviders(FakeProviders):
    def __init__(self, script: FakeScript, url: str):
        super().__init__(script)
        self.url = url

    def tts_members(self, compiled: CompiledCall) -> list[FrameProcessor]:
        return [KahiyeSarvamTTS(api_key="test", url=self.url, sample_rate=8000)]


async def test_end_call_ends_the_call_with_the_real_sarvam_tts():
    script = FakeScript(
        transcripts=["theek hai"], replies=[FakeTurn("theek hai. alvida!", tool=("end_call", {"reason": "goals_met"}))]
    )
    texts: list[str] = []

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("theek_hai"))
        while not driven.media.closed.is_set():
            await driven.media.send_silence(0.2)

    async with bulbul(texts) as url:
        driven = await drive(COMPILED, script, caller, providers=SarvamTTSProviders(script, url))
    farewell = COMPILED.fixed_texts["hi-IN"]["farewell"].text
    assert driven.ends == ["goals_met"]
    assert texts == ["theek hai.", "alvida!", farewell]
    assert [(t.role, t.source, t.spoken_text) for t in driven.record.turns][-1] == ("assistant", "system", farewell)
    assert driven.media.closed.is_set()
