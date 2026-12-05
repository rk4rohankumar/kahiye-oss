import asyncio
import math
import time
from typing import cast

import numpy as np
from aiortc import AudioStreamTrack, MediaStreamTrack, RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame

from kahiye.contracts.webrtc import WebRTCOffer

SPEECH_RMS = 500


class Microphone(AudioStreamTrack):
    def __init__(self) -> None:
        super().__init__()
        self.speak_frames = 0
        self.quiet = asyncio.Event()

    async def recv(self) -> AudioFrame:
        frame = cast(AudioFrame, await super().recv())
        if self.speak_frames > 0:
            self.speak_frames -= 1
            if self.speak_frames == 0:
                self.quiet.set()
            t = (np.arange(frame.samples) + (frame.pts or 0)) / frame.sample_rate
            tone = (0.5 * 32767 * np.sin(2 * math.pi * 440 * t)).astype(np.int16)
            frame.planes[0].update(tone.tobytes())
        return frame


class FakeBrowser:
    """A browser peer on loopback: a host-candidate-only aiortc client with a microphone that can speak."""

    def __init__(self) -> None:
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.mic = Microphone()
        self.pc.addTrack(self.mic)
        self.pc.createDataChannel("chat")
        self.first_audio_at: float | None = None
        self.heard = asyncio.Event()
        self.listening: asyncio.Task[None] | None = None

        @self.pc.on("track")
        def on_track(track: MediaStreamTrack) -> None:
            self.listening = asyncio.ensure_future(self.listen(track))

    async def offer(self) -> WebRTCOffer:
        await self.pc.setLocalDescription(await self.pc.createOffer())
        return WebRTCOffer(sdp=self.pc.localDescription.sdp, type="offer")

    async def accept(self, answer: dict[str, str]) -> None:
        await self.pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))

    async def speak(self, seconds: float) -> None:
        self.mic.quiet.clear()
        self.mic.speak_frames = round(seconds / 0.02)
        await self.mic.quiet.wait()

    async def listen(self, track: MediaStreamTrack) -> None:
        try:
            while True:
                frame = cast(AudioFrame, await track.recv())
                pcm = frame.to_ndarray().astype(np.float64)
                if self.first_audio_at is None and pcm.size and float(np.sqrt(np.mean(pcm**2))) >= SPEECH_RMS:
                    self.first_audio_at = time.time()
                    self.heard.set()
        except MediaStreamError:
            return

    async def close(self) -> None:
        await self.pc.close()
        if self.listening is not None:
            self.listening.cancel()
