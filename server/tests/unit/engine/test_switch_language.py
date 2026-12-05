import asyncio
import base64
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from call_driver import Driven, clip, drive_session, events, logged, spoken, until, until_closed
from compile_fixtures import bilingual_inputs, compile_inputs
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.transcriptions.language import Language
from pipecat_strict import PIPECAT_STRICT
from sarvam_sim import sarvam_server, send
from websockets.asyncio.server import ServerConnection, serve

from kahiye.compiler import compile_call, load_platform_texts, render
from kahiye.contracts import CompiledCall
from kahiye.engine.fakes import FakeProviders, FakeScript, FakeSTT, FakeTTS, FakeTurn
from kahiye.engine.pipeline import KahiyeSarvamSTT, KahiyeSarvamTTS

pytestmark = PIPECAT_STRICT
BILINGUAL = compile_call(bilingual_inputs(tools={"builtins": {"switch_language": True}}))
CHUNK = base64.b64encode(bytes(640)).decode()


@asynccontextmanager
async def bulbul(messages: list[dict[str, Any]]) -> AsyncIterator[str]:
    async def speak(socket: ServerConnection) -> None:
        async for message in socket:
            msg = json.loads(message)
            messages.append(msg)
            if msg.get("type") == "text":
                for _ in range(10):
                    await send(socket, {"type": "audio", "data": {"audio": CHUNK, "request_id": "r1"}})
                    await asyncio.sleep(0.02)
            elif msg.get("type") == "flush":
                await send(socket, {"type": "event", "data": {"event_type": "final", "request_id": "r1"}})

    async with serve(speak, "127.0.0.1", 0) as server:
        host, port = next(iter(server.sockets)).getsockname()[:2]
        yield f"ws://{host}:{port}/text-to-speech/ws"


class SarvamProviders(FakeProviders):
    def __init__(self, script: FakeScript, stt_url: str, tts_url: str):
        super().__init__(script)
        self.stt_url, self.tts_url = stt_url, tts_url

    def stt_members(self, compiled: CompiledCall) -> list[FrameProcessor]:
        settings = SarvamRealtimeSTTService.Settings(language_code="hi-IN")
        stt = KahiyeSarvamSTT(
            api_key="test", base_url=self.stt_url, sample_rate=16000, enable_eager_end_of_turn=False, settings=settings
        )
        return [stt]

    def tts_members(self, compiled: CompiledCall) -> list[FrameProcessor]:
        voice = compiled.providers.tts["hi-IN"]
        settings = SarvamTTSService.Settings(voice=voice.speaker, language=Language("hi-IN"))
        return [KahiyeSarvamTTS(api_key="test", url=self.tts_url, sample_rate=8000, settings=settings)]


async def test_switch_language_reaches_the_real_sarvam_services_without_a_reconnect():
    sockets: list[ServerConnection] = []
    stt_messages: list[dict[str, Any]] = []
    tts_messages: list[dict[str, Any]] = []

    async def stt(socket: ServerConnection) -> None:
        sockets.append(socket)
        async for message in socket:
            if isinstance(message, str):
                stt_messages.append(json.loads(message))

    async def switch(driven: Driven) -> None:
        await driven.session.switch_language("en-IN")

    async def caller(driven: Driven) -> None:
        await until(driven, lambda: any(m.get("event") == "config.update" for m in stt_messages))
        await driven.session.close("goals_met", "farewell")
        await until_closed(driven)

    script = FakeScript()
    async with sarvam_server(stt) as stt_url, bulbul(tts_messages) as tts_url:
        driven = await drive_session(
            BILINGUAL, script, caller, on_connected=switch, providers=SarvamProviders(script, stt_url, tts_url)
        )
    stt_member, tts_member = driven.handle.stt.services[0], driven.handle.tts.services[0]
    voice = BILINGUAL.providers.tts["en-IN"]
    assert isinstance(stt_member, KahiyeSarvamSTT) and isinstance(tts_member, KahiyeSarvamTTS)
    assert (stt_member._settings.language_code, tts_member._settings.voice) == ("en-IN", voice.speaker)
    assert [m for m in stt_messages if m.get("event") == "config.update"] == [
        {"event": "config.update", "language_code": "en-IN"}
    ]
    assert len(sockets) == 1 and events(driven, "stt_reconnect") == []
    config = [m["data"] for m in tts_messages if m.get("type") == "config"][-1]
    assert (config["speaker"], config["target_language_code"]) == (voice.speaker, "en-IN")
    texts = [m["data"]["text"] for m in tts_messages if m.get("type") == "text"]
    assert texts == [BILINGUAL.fixed_texts["en-IN"]["farewell"].text]
    assert driven.media.closed.is_set() and not logged(driven, "pipeline_hard_cancelled")


async def test_switch_language_changes_stt_tts_fixed_texts_and_adds_a_note():
    script = FakeScript(
        transcripts=["English please", "thank you"],
        replies=[
            FakeTurn(tool=("switch_language", {"locale": "en-IN"})),
            FakeTurn("Sure, how can I help?"),
            FakeTurn(tool=("end_call", {"reason": "goals_met"})),
        ],
    )

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("haan_bataiye"))
        await until(driven, lambda: len(script.requests) >= 2)
        await driven.media.send_silence(2.5)
        await driven.media.send_audio(clip("theek_hai"))
        await until_closed(driven)

    driven = await drive_session(BILINGUAL, script, caller)
    stt, tts = driven.handle.stt.services[0], driven.handle.tts.services[0]
    assert isinstance(stt, FakeSTT) and isinstance(tts, FakeTTS)
    note = render(load_platform_texts().language_switch_note, {"locale": "en-IN"}, strict=True)
    assert events(driven, "language_switch") == [{"from": "hi-IN", "to": "en-IN"}]
    assert events(driven, "platform_note") == [{"kind": "language_switch", "text": note}]
    assert (stt._settings.language, tts._settings.voice) == (
        Language("en-IN"),
        BILINGUAL.providers.tts["en-IN"].speaker,
    )
    assert any(note in json.dumps(message, ensure_ascii=False) for message in script.requests[1].messages)
    assert spoken(driven)[-1] == BILINGUAL.fixed_texts["en-IN"]["farewell"].text and driven.ends == ["goals_met"]


async def test_unsupported_locale_is_refused():
    results: list[dict[str, Any]] = []

    async def switch(driven: Driven) -> None:
        results.append(await driven.session.switch_language("en-IN"))
        await driven.media.disconnect()

    async def wait(driven: Driven) -> None:
        await driven.session.handle.running

    driven = await drive_session(compile_call(compile_inputs()), FakeScript(), wait, on_connected=switch)
    assert results == [{"status": "unsupported"}] and driven.session.language == "hi-IN"
    assert events(driven, "language_switch") == []
