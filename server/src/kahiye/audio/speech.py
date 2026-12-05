import base64
import io
import struct
import wave
from typing import Protocol

import audioop
import httpx

from kahiye.contracts import Locale, Voice
from kahiye.core.settings import Settings

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
SARVAM_TIMEOUT_S = 10.0
ERROR_BODY_CHARS = 200
RATE = 8000
FAKE_PERIOD = struct.pack("<16h", *([64] * 8 + [-64] * 8))


class SpeechError(Exception):
    pass


class Speech(Protocol):
    async def synthesise(self, text: str, locale: Locale, voice: Voice) -> bytes: ...


class SarvamSpeech:
    def __init__(self, http: httpx.AsyncClient, api_key: str | None):
        self.http = http
        self.api_key = api_key

    async def synthesise(self, text: str, locale: Locale, voice: Voice) -> bytes:
        if self.api_key is None:
            raise SpeechError("missing settings: KAHIYE_SARVAM_API_KEY")
        body = {
            "text": text,
            "target_language_code": locale,
            "speaker": voice.speaker,
            "speech_sample_rate": RATE,
            "enable_preprocessing": True,
            "model": voice.model,
            "pace": 1.0 if voice.pace is None else voice.pace,
        }
        if voice.temperature is not None:
            body["temperature"] = voice.temperature
        headers = {"api-subscription-key": self.api_key}
        try:
            response = await self.http.post(SARVAM_TTS_URL, json=body, headers=headers, timeout=SARVAM_TIMEOUT_S)
        except httpx.HTTPError as err:
            raise SpeechError(f"Sarvam TTS request failed: {err!r}") from err
        if response.status_code != 200:
            first = (response.text.strip().splitlines() or [""])[0][:ERROR_BODY_CHARS]
            raise SpeechError(f"Sarvam TTS returned {response.status_code}: {first}")
        try:
            with wave.open(io.BytesIO(base64.b64decode(response.json()["audios"][0]))) as reader:
                shape = (reader.getnchannels(), reader.getsampwidth(), reader.getframerate())
                pcm = reader.readframes(reader.getnframes())
        except (KeyError, IndexError, TypeError, ValueError, EOFError, wave.Error) as err:
            raise SpeechError(f"unreadable Sarvam TTS response: {err!r}") from err
        if shape != (1, 2, RATE):
            raise SpeechError(f"Sarvam TTS returned {shape} (channels, width, rate), expected mono 16-bit 8000 Hz")
        return audioop.lin2ulaw(pcm, 2)


class FakeSpeech:
    async def synthesise(self, text: str, locale: Locale, voice: Voice) -> bytes:
        ms = max(300, 60 * len(text))
        return audioop.lin2ulaw(FAKE_PERIOD * (ms // 2), 2)


def speech_for(settings: Settings, http: httpx.AsyncClient) -> Speech:
    if settings.provider_mode == "fake":
        return FakeSpeech()
    key = settings.sarvam_api_key
    return SarvamSpeech(http, key.get_secret_value() if key else None)
