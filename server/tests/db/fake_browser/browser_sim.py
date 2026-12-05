import asyncio
import fractions
import time
from collections import deque
from pathlib import Path
from typing import Any, cast

import audioop
import httpx
import numpy as np
from aiortc import AudioStreamTrack, MediaStreamTrack, RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame

from kahiye.contracts import TestCallStarted
from kahiye.contracts.webrtc import WebRTCOffer

CLIPS = Path(__file__).parents[2] / "fixtures" / "audio"
RATE = 48_000
FRAME_SAMPLES = RATE // 50
AGENT_RMS = 20
CONNECT_TIMEOUT_S = 5.0


def clip(name: str) -> np.ndarray:
    """A committed 8 kHz μ-law clip as 48 kHz PCM, the rate a browser microphone delivers."""
    narrow = np.frombuffer(audioop.ulaw2lin((CLIPS / f"{name}.ulaw").read_bytes(), 2), dtype=np.int16)
    wide = np.interp(np.arange(len(narrow) * 6) / 6, np.arange(len(narrow)), narrow.astype(np.float64))
    return wide.astype(np.int16)


def tone(freq: float, seconds: float, *, dbfs: float = -6.0) -> np.ndarray:
    t = np.arange(round(RATE * seconds)) / RATE
    return (10 ** (dbfs / 20) * 32767 * np.sin(2 * np.pi * freq * t)).astype(np.int16)


class ClipMicrophone(MediaStreamTrack):
    """A 48 kHz mono microphone paced in real time: queued samples first, silence otherwise."""

    kind = "audio"

    def __init__(self) -> None:
        super().__init__()
        self._queued: deque[np.ndarray] = deque()
        self._drained = asyncio.Event()
        self._drained.set()
        self._started: float | None = None
        self._pts = 0

    async def play(self, samples: np.ndarray) -> None:
        padded = np.concatenate([samples, np.zeros(-len(samples) % FRAME_SAMPLES, dtype=np.int16)])
        self._drained.clear()
        self._queued.extend(np.split(padded, len(padded) // FRAME_SAMPLES))
        await self._drained.wait()

    async def recv(self) -> AudioFrame:
        if self.readyState != "live":
            raise MediaStreamError
        if self._started is None:
            self._started = time.monotonic()
        else:
            await asyncio.sleep(max(0.0, self._started + self._pts / RATE - time.monotonic()))
        if self._queued:
            samples = self._queued.popleft()
        else:
            samples = np.zeros(FRAME_SAMPLES, dtype=np.int16)
            self._drained.set()
        frame = AudioFrame.from_ndarray(samples.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate, frame.pts, frame.time_base = RATE, self._pts, fractions.Fraction(1, RATE)
        self._pts += FRAME_SAMPLES
        return frame


class FakeBrowser:
    """The widget's half of a browser test call: the api POST, then an aiortc peer standing in for the browser."""

    def __init__(self) -> None:
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.mic = ClipMicrophone()
        self.pc.addTrack(self.mic)
        self.channel = self.pc.createDataChannel("chat")
        self.posted_at: float | None = None
        self.connected_at: float | None = None
        self.pc_id: str | None = None
        self.allowed_origin: str | None = None
        self.offered_at: float | None = None
        self.first_audio_at: float | None = None
        self._voiced_s = 0.0
        self._last_voice_at: float | None = None
        self._listening: asyncio.Task[None] | None = None
        self._connected = asyncio.Event()

        @self.pc.on("connectionstatechange")
        def on_state() -> None:
            if self.pc.connectionState == "connected":
                self._connected.set()

        @self.pc.on("track")
        def on_track(track: MediaStreamTrack) -> None:
            self._listening = asyncio.ensure_future(self._listen(track))

    async def start(self, api: httpx.AsyncClient, headers: dict[str, str], body: dict[str, Any]) -> TestCallStarted:
        self.posted_at = time.monotonic()
        response = await api.post("/api/v1/test-calls", json=body, headers=headers)
        assert response.status_code == 201, response.text
        return TestCallStarted.model_validate(response.json())

    async def connect(self, engine_url: str, offer_url: str, *, origin: str) -> None:
        assert offer_url.startswith(f"{engine_url}/webrtc/"), offer_url
        await self.pc.setLocalDescription(await self.pc.createOffer())
        offer = {"sdp": self.pc.localDescription.sdp, "type": "offer"}
        async with httpx.AsyncClient(timeout=10.0, headers={"Origin": origin}) as http:
            self.offered_at = time.time()
            answered = await http.post(offer_url, json=offer)
            assert answered.status_code == 200, answered.text
            self.allowed_origin = answered.headers.get("access-control-allow-origin")
            answer = answered.json()
            self.pc_id = answer["pc_id"]
            await self.pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
            patched = await http.patch(offer_url, json={"pc_id": self.pc_id, "candidates": []})
            assert patched.status_code == 204, patched.text
        await asyncio.wait_for(self._connected.wait(), CONNECT_TIMEOUT_S)
        self.connected_at = time.monotonic()

    def received_audio_s(self) -> float:
        """Seconds of audible agent audio heard so far."""
        return self._voiced_s

    def quiet_for_s(self) -> float:
        return 0.0 if self._last_voice_at is None else time.monotonic() - self._last_voice_at

    async def say(self, samples: np.ndarray) -> None:
        await self.mic.play(samples)

    async def close(self) -> None:
        """The tab closes: the peer goes away without any message."""
        try:
            await self.pc.close()
        finally:
            if self._listening is not None:
                self._listening.cancel()
                await asyncio.gather(self._listening, return_exceptions=True)

    async def _listen(self, track: MediaStreamTrack) -> None:
        try:
            while True:
                frame = cast(AudioFrame, await track.recv())
                pcm = frame.to_ndarray().astype(np.float64)
                if pcm.size and float(np.sqrt(np.mean(pcm**2))) >= AGENT_RMS:
                    if self.first_audio_at is None:
                        self.first_audio_at = time.time()
                    self._voiced_s += frame.samples / frame.sample_rate
                    self._last_voice_at = time.monotonic()
        except MediaStreamError:
            return


async def make_offer() -> WebRTCOffer:
    """A real browser-shaped offer (audio track and a chat channel) from a host-candidate-only peer."""
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    try:
        pc.addTrack(AudioStreamTrack())
        pc.createDataChannel("chat")
        await pc.setLocalDescription(await pc.createOffer())
        return WebRTCOffer(sdp=pc.localDescription.sdp, type="offer")
    finally:
        await pc.close()
