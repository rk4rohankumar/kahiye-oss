import base64
import json
import time
import wave
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from pipecat.frames.frames import Frame, InterruptionFrame, OutputAudioRawFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor, FrameProcessorSetup
from pipecat.serializers.plivo import PlivoFrameSerializer
from pipecat.turns.user_start import MinWordsUserTurnStartStrategy
from pipecat.turns.user_stop import ExternalUserTurnStopStrategy

from spike1a.app import create_app
from spike1a.bot import CapturingPlivoSerializer, build_services, make_run_call, user_params
from spike1a.state import ModeStore


async def test_barge_in_records_bot_audio_age_ms(capture):
    serializer = CapturingPlivoSerializer(
        stream_id="s-1",
        call_id="c-1",
        params=PlivoFrameSerializer.InputParams(auto_hang_up=False),
        capture=capture,
        call_uuid="c-1",
    )
    await serializer.setup(
        FrameProcessorSetup(
            clock=MagicMock(), task_manager=MagicMock(), pipeline_worker=MagicMock(),
            audio_in_sample_rate=8000, audio_out_sample_rate=8000,
        )
    )

    await serializer.serialize(InterruptionFrame())
    await serializer.serialize(OutputAudioRawFrame(audio=b"\x00\x00" * 160, sample_rate=8000, num_channels=1))
    await serializer.serialize(InterruptionFrame())

    clears = [e for e in capture.read() if e["kind"] == "ws_out" and e["event"] == "clearAudio"]
    assert len(clears) == 2
    assert clears[0]["bot_audio_age_ms"] is None
    assert isinstance(clears[1]["bot_audio_age_ms"], int)
    assert 0 <= clears[1]["bot_audio_age_ms"] < 1000


def test_services_are_configured_explicitly(settings):
    stt, llm, tts = build_services(settings)
    assert (stt._settings.model, stt._settings.language_code, stt._settings.mode) == ("saaras:v4", "hi-IN", "codemix")
    assert (stt._endpointing, stt._init_sample_rate, stt._keepalive_timeout) == ("vad", 16000, 10.0)
    assert (stt._settings.stream_type, stt._settings.silence_duration_ms) == ("fast", 500)
    assert (llm._settings.model, llm._settings.max_tokens, llm._settings.temperature) == ("claude-haiku-4-5", 200, 0.3)
    assert (tts._settings.model, tts._settings.voice, tts._init_sample_rate) == ("bulbul:v3", "priya", 8000)


def test_turn_starts_on_words_and_stops_on_sarvam_endpointing():
    p = user_params()
    vad = p.vad_analyzer.params
    assert (vad.confidence, vad.start_secs, vad.stop_secs, vad.min_volume) == (0.7, 0.4, 0.2, 0.0)
    (start,) = p.user_turn_strategies.start
    (stop,) = p.user_turn_strategies.stop
    assert isinstance(start, MinWordsUserTurnStartStrategy) and start._min_words == 2
    assert isinstance(stop, ExternalUserTurnStopStrategy) and stop._timeout == 0.2 and stop.wait_for_transcript


class Passthrough(FrameProcessor):
    """Stands in for STT, LLM and TTS: forwards every frame, so the recorder sees the caller's audio."""

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


def fake_services(_settings):
    return Passthrough(), Passthrough(), Passthrough()


def test_fake_plivo_call_runs_the_real_handler_and_ends_on_hangup(settings, capture, tmp_path):
    app = create_app(settings, capture, ModeStore(tmp_path / "mode.json"), make_run_call(settings, capture, fake_services))
    silence = base64.b64encode(b"\xff" * 160).decode()
    with TestClient(app).websocket_connect("/ws/c-1") as ws:
        ws.send_text(json.dumps({"event": "start", "start": {"callId": "c-1", "streamId": "s-1"}}))
        for n in range(25):
            # Real Plivo media frames arrive every 20 ms; pacing them here avoids racing the
            # recorder's start (on_client_connected runs as a task) the way a tight loop would.
            time.sleep(0.02)
            ws.send_text(json.dumps({"event": "media", "sequenceNumber": n + 2, "media": {"payload": silence}}))
    events = capture.read()
    kinds = [e["kind"] for e in events]
    assert kinds[0] == "ws_start"
    assert kinds.count("ws_in") == 25
    assert kinds[-1] == "call_ended" and kinds.count("call_ended") == 1
    assert "ws_disconnected" in kinds
    started = [e for e in events if e["kind"] == "call_started"]
    assert len(started) == 1 and started[0]["in_rate"] == 16000
    recordings = [e for e in events if e["kind"] == "recording"]
    assert len(recordings) == 1
    with wave.open(recordings[0]["path"]) as wav:
        assert (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) == (2, 8000, 2)
        assert wav.getnframes() > 0
    assert Path(recordings[0]["path"]).exists()
