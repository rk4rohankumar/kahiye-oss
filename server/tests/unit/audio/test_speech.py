import base64
import io
import json
import struct
import wave

import audioop
import httpx
import pytest
import respx
from pydantic import SecretStr

from kahiye.audio import FakeSpeech, SarvamSpeech, SpeechError, speech_for
from kahiye.audio.speech import SARVAM_TTS_URL
from kahiye.contracts import Voice
from kahiye.core.settings import Settings

PCM = struct.pack("<4h", 0, 1000, -1000, 32767) * 200
VOICE = Voice(speaker="shubh", pace=1.0)


def wav(pcm: bytes = PCM, *, channels: int = 1, rate: int = 8000) -> str:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(pcm)
    return base64.b64encode(buffer.getvalue()).decode()


@pytest.fixture
def sarvam():
    with respx.mock(assert_all_called=False) as mock:
        yield mock.post(SARVAM_TTS_URL).respond(200, json={"request_id": "r1", "audios": [wav()]})


async def synthesise(voice: Voice = VOICE, *, key: str | None = "sarvam-test-key") -> bytes:
    async with httpx.AsyncClient() as http:
        return await SarvamSpeech(http, key).synthesise("नमस्ते", "hi-IN", voice)


async def test_sarvam_request_body_matches_the_live_voice_settings(sarvam):
    await synthesise()
    request = sarvam.calls.last.request
    assert (request.method, str(request.url)) == ("POST", "https://api.sarvam.ai/text-to-speech")
    assert request.headers["api-subscription-key"] == "sarvam-test-key"
    assert json.loads(request.content) == {
        "text": "नमस्ते",
        "target_language_code": "hi-IN",
        "speaker": "shubh",
        "speech_sample_rate": 8000,
        "enable_preprocessing": True,
        "model": "bulbul:v3",
        "pace": 1.0,
    }
    assert request.extensions["timeout"] == {"connect": 10.0, "read": 10.0, "write": 10.0, "pool": 10.0}


async def test_sarvam_sends_temperature_only_when_set(sarvam):
    await synthesise(Voice(speaker="anushka", pace=1.2, temperature=0.4))
    body = json.loads(sarvam.calls.last.request.content)
    assert (body["speaker"], body["pace"], body["temperature"]) == ("anushka", 1.2, 0.4)
    await synthesise(Voice(speaker="shubh"))
    body = json.loads(sarvam.calls.last.request.content)
    assert body["pace"] == 1.0
    assert "temperature" not in body


async def test_sarvam_wav_becomes_ulaw_8k(sarvam):
    assert await synthesise() == audioop.lin2ulaw(PCM, 2)


@pytest.mark.parametrize(
    "response, message",
    [
        (httpx.Response(403, json={"error": {"message": "invalid key"}}), "Sarvam TTS returned 403"),
        (httpx.Response(200, json={"audios": [wav(rate=22050)]}), "expected mono 16-bit 8000 Hz"),
        (httpx.Response(200, json={"audios": [wav(PCM * 2, channels=2)]}), "expected mono 16-bit 8000 Hz"),
        (httpx.Response(200, json={"audios": []}), "unreadable Sarvam TTS response"),
        (httpx.Response(200, text="<html>"), "unreadable Sarvam TTS response"),
        (httpx.ConnectTimeout("timed out"), "Sarvam TTS request failed"),
    ],
    ids=["403", "22050-hz", "stereo", "no-audio", "html", "connect-timeout"],
)
async def test_sarvam_error_status_raises_speech_error(sarvam, response, message):
    sarvam.mock(side_effect=[response])
    with pytest.raises(SpeechError, match=message):
        await synthesise()


async def test_sarvam_without_a_key_raises_before_any_request(sarvam):
    with pytest.raises(SpeechError, match="missing settings: KAHIYE_SARVAM_API_KEY"):
        await synthesise(key=None)
    assert sarvam.call_count == 0


async def test_fake_speech_is_near_silent_and_proportional_to_text():
    fake = FakeSpeech()
    short = await fake.synthesise("haan", "hi-IN", VOICE)
    long = await fake.synthesise("x" * 20, "hi-IN", VOICE)
    assert (len(short), len(long)) == (300 * 8, 20 * 60 * 8)
    samples = struct.unpack(f"<{len(long)}h", audioop.ulaw2lin(long, 2))
    assert set(samples) == {max(samples), -max(samples)} and 0 < max(samples) <= 64


def test_speech_for_picks_the_fake_only_in_fake_mode():
    http = httpx.AsyncClient()
    assert isinstance(speech_for(Settings(env="test", provider_mode="fake"), http), FakeSpeech)
    live = speech_for(Settings(env="test", sarvam_api_key=SecretStr("sarvam-test-key")), http)
    assert isinstance(live, SarvamSpeech) and (live.http, live.api_key) == (http, "sarvam-test-key")
    keyless = speech_for(Settings(env="dev"), http)
    assert isinstance(keyless, SarvamSpeech) and keyless.api_key is None


async def test_prerender_error_body_is_bounded():
    body = "<html>" + "x" * 500 + "\n<body>gateway</body>\n</html>"
    with respx.mock() as mock:
        mock.post(SARVAM_TTS_URL).respond(502, text=body)
        with pytest.raises(SpeechError) as caught:
            await synthesise()
    assert str(caught.value) == "Sarvam TTS returned 502: " + ("<html>" + "x" * 500)[:200]
