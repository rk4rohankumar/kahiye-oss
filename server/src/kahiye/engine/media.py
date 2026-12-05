import asyncio
import base64
import contextlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

import structlog
from aiortc.sdp import candidate_from_sdp
from pipecat.audio.utils import create_stream_resampler, pcm_to_ulaw, ulaw_to_pcm
from pipecat.frames.frames import AudioRawFrame, Frame, InputAudioRawFrame, InterruptionFrame, OutputAudioRawFrame
from pipecat.serializers.plivo import PlivoFrameSerializer
from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import (
    SmallWebRTCCallbacks,
    SmallWebRTCClient,
    SmallWebRTCTransport,
)
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport
from starlette.types import Message
from starlette.websockets import WebSocket

from kahiye.contracts.webrtc import IcePatch, WebRTCOffer
from kahiye.engine.processors import percentile
from kahiye.telephony.base import StreamStart

BARGE_IN_AGE_MS = 100
FRAME_BYTES = 160
FRAME_S = 0.02
MEDIA_RATE_LOW = 45
NARROW_RATE = 8000
WEBRTC_CONNECT_TIMEOUT_S = 15
MAX_PEERS = 64
logger = structlog.get_logger()


class MediaMeter(Protocol):
    ending: bool
    holding: Callable[[], bool]
    emit: Callable[[str, dict[str, Any]], object]

    @property
    def barge_ins(self) -> int | None: ...

    @property
    def first_play_at(self) -> float | None: ...

    @property
    def media_in_per_s_p5(self) -> float | None: ...


class CallMedia(Protocol):
    @property
    def meter(self) -> MediaMeter: ...

    def transport(self) -> BaseTransport: ...


class KahiyePlivoSerializer(PlivoFrameSerializer):
    def __init__(self, start: StreamStart, *, holding: Callable[[], bool] = lambda: False):
        super().__init__(
            stream_id=start.stream_id,
            call_id=start.call_id,
            params=PlivoFrameSerializer.InputParams(auto_hang_up=False),
        )
        self.holding = holding
        self.emit: Callable[[str, dict[str, Any]], object] = lambda kind, payload: None
        self.first_play_at: float | None = None
        self.ending = False
        self.barge_ins = 0
        self.media_counts: list[int] = []
        self._last_play: float | None = None
        self._media_from: float | None = None
        self._rate_low = False

    @property
    def media_in_per_s_p5(self) -> float | None:
        return percentile(self.media_counts[1:-1], 5)

    def count_media(self, now: float) -> None:
        if self._media_from is None:
            self._media_from = now
        second = int(now - self._media_from)
        while len(self.media_counts) <= second:
            done = len(self.media_counts) - 1
            if done >= 1 and not self._rate_low and self.media_counts[done] < MEDIA_RATE_LOW:
                self._rate_low = True
                self.emit("media_rate_low", {"at_s": done, "count": self.media_counts[done]})
            self.media_counts.append(0)
        self.media_counts[second] += 1

    async def deserialize(self, data: str | bytes) -> Frame | None:
        with contextlib.suppress(ValueError):
            if json.loads(data).get("event") == "media":
                self.count_media(time.monotonic())
        return await super().deserialize(data)

    async def serialize(self, frame: Frame) -> str | bytes | None:
        if isinstance(frame, InterruptionFrame) and self.holding():
            logger.info("clear_audio_held")
            return None
        out = await super().serialize(frame)
        if out is None:
            return out
        if isinstance(frame, AudioRawFrame):
            self._last_play = time.monotonic()
            if self.first_play_at is None:
                self.first_play_at = time.time()
        elif isinstance(frame, InterruptionFrame):
            age = None if self._last_play is None else round((time.monotonic() - self._last_play) * 1000)
            barge_in = not self.ending and age is not None and age < BARGE_IN_AGE_MS
            if barge_in:
                self.barge_ins += 1
            logger.info("clear_audio", bot_audio_age_ms=age, barge_in=barge_in)
            self.emit("barge_in", {"bot_audio_age_ms": age, "counted": barge_in})
        return out


@dataclass
class PlivoMedia:
    websocket: WebSocket
    start: StreamStart
    serializer: KahiyePlivoSerializer = field(init=False)

    def __post_init__(self):
        self.serializer = KahiyePlivoSerializer(self.start)

    @property
    def meter(self) -> KahiyePlivoSerializer:
        return self.serializer

    def transport(self) -> FastAPIWebsocketTransport:
        params = FastAPIWebsocketParams(
            audio_in_enabled=True, audio_out_enabled=True, add_wav_header=False, serializer=self.serializer
        )
        return FastAPIWebsocketTransport(websocket=self.websocket, params=params)


def plivo_media_frame(stream_id: str, seq: int, chunk: bytes, timestamp_ms: int) -> str:
    media = {
        "track": "inbound",
        "timestamp": str(timestamp_ms),
        "chunk": seq,
        "payload": base64.b64encode(chunk).decode(),
    }
    message = {"sequenceNumber": seq, "streamId": stream_id, "event": "media", "media": media, "extra_headers": "{}"}
    return json.dumps(message, separators=(",", ":"))


@dataclass
class FakeMedia(PlivoMedia):
    inbox: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    sent: list[dict[str, Any]] = field(default_factory=list)
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    seq: int = 0

    @classmethod
    async def create(cls, start: StreamStart) -> "FakeMedia":
        inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        sent: list[dict[str, Any]] = []
        closed = asyncio.Event()

        async def send(message: Message) -> None:
            if message["type"] == "websocket.send" and message.get("text"):
                sent.append(json.loads(message["text"]))
            elif message["type"] == "websocket.close":
                closed.set()

        websocket = WebSocket({"type": "websocket", "path": "/ws/fake", "headers": []}, inbox.get, send)
        await inbox.put({"type": "websocket.connect"})
        await websocket.accept()
        return cls(websocket, start, inbox, sent, closed)

    async def send_audio(self, ulaw: bytes) -> None:
        began = time.monotonic()
        for index in range(0, len(ulaw), FRAME_BYTES):
            self.seq += 1
            text = plivo_media_frame(
                self.start.stream_id, self.seq, ulaw[index : index + FRAME_BYTES], round(time.time() * 1000)
            )
            await self.inbox.put({"type": "websocket.receive", "text": text})
            await asyncio.sleep(max(0.0, began + (index // FRAME_BYTES + 1) * FRAME_S - time.monotonic()))

    async def send_silence(self, seconds: float) -> None:
        await self.send_audio(b"\xff" * (round(seconds / FRAME_S) * FRAME_BYTES))

    async def disconnect(self) -> None:
        await self.inbox.put({"type": "websocket.disconnect", "code": 1000})

    def events(self, name: str) -> list[dict[str, Any]]:
        return [message for message in self.sent if message.get("event") == name]


class Narrowband:
    def __init__(self, rate: int):
        self.rate = rate
        self._down, self._up = create_stream_resampler(), create_stream_resampler()

    async def __call__(self, pcm: bytes) -> bytes:
        ulaw = await pcm_to_ulaw(pcm, self.rate, NARROW_RATE, self._down)
        return await ulaw_to_pcm(ulaw, NARROW_RATE, self.rate, self._up)


def _no_emit(kind: str, payload: dict[str, Any]) -> None:
    return None


@dataclass
class WebRTCMeter:
    ending: bool = False
    holding: Callable[[], bool] = lambda: False
    emit: Callable[[str, dict[str, Any]], object] = _no_emit
    barge_ins: int | None = None
    first_play_at: float | None = None
    media_in_per_s_p5: float | None = None


class KahiyeWebRTCClient(SmallWebRTCClient):
    def __init__(
        self,
        connection: SmallWebRTCConnection,
        callbacks: SmallWebRTCCallbacks,
        *,
        narrowband: bool,
        meter: WebRTCMeter,
    ):
        super().__init__(connection, callbacks)
        self.narrowband = narrowband
        self.meter = meter
        self._narrow_in: Narrowband | None = None
        self._narrow_out: Narrowband | None = None

    async def read_audio_frame(self):
        async for frame in super().read_audio_frame():
            if self.narrowband:
                if self._narrow_in is None or self._narrow_in.rate != frame.sample_rate:
                    self._narrow_in = Narrowband(frame.sample_rate)
                audio = await self._narrow_in(frame.audio)
                if not audio:
                    continue
                narrowed = InputAudioRawFrame(
                    audio=audio,
                    sample_rate=frame.sample_rate,
                    num_channels=frame.num_channels,
                )
                narrowed.pts = frame.pts
                frame = narrowed
            yield frame

    async def write_audio_frame(self, frame: OutputAudioRawFrame) -> bool:
        if not self._can_send():
            return False
        if self.narrowband:
            if self._narrow_out is None or self._narrow_out.rate != frame.sample_rate:
                self._narrow_out = Narrowband(frame.sample_rate)
            frame = OutputAudioRawFrame(await self._narrow_out(frame.audio), frame.sample_rate, frame.num_channels)
        written = await super().write_audio_frame(frame)
        if written and self.meter.first_play_at is None:
            self.meter.first_play_at = time.time()
        return written


class KahiyeWebRTCTransport(SmallWebRTCTransport):
    def __init__(
        self, connection: SmallWebRTCConnection, params: TransportParams, *, narrowband: bool, meter: WebRTCMeter
    ):
        super().__init__(connection, params)
        self._client = KahiyeWebRTCClient(connection, self._callbacks, narrowband=narrowband, meter=meter)


@dataclass
class WebRTCMedia:
    connection: SmallWebRTCConnection
    narrowband: bool = True
    meter: WebRTCMeter = field(default_factory=WebRTCMeter)

    def transport(self) -> KahiyeWebRTCTransport:
        params = TransportParams(audio_in_enabled=True, audio_out_enabled=True)
        return KahiyeWebRTCTransport(self.connection, params, narrowband=self.narrowband, meter=self.meter)


class PeerLimitReached(Exception):
    pass


@dataclass
class _Peer:
    connection: SmallWebRTCConnection
    call_id: UUID
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    watchdog: asyncio.Task[None] | None = None


class WebRTCPeers:
    def __init__(self, *, limit: int = MAX_PEERS, connect_timeout_s: float = WEBRTC_CONNECT_TIMEOUT_S):
        self.limit = limit
        self.connect_timeout_s = connect_timeout_s
        self._peers: dict[str, _Peer] = {}
        self._opening = 0

    def __len__(self) -> int:
        return len(self._peers)

    async def open(
        self, offer: WebRTCOffer, *, call_id: UUID, ice_servers: list[str]
    ) -> tuple[SmallWebRTCConnection, dict[str, str]]:
        if len(self._peers) + self._opening >= self.limit:
            raise PeerLimitReached(f"{self.limit} browser peers are open on this replica")
        self._opening += 1
        connection = SmallWebRTCConnection(ice_servers=ice_servers, connection_timeout_secs=WEBRTC_CONNECT_TIMEOUT_S)
        try:
            await connection.initialize(sdp=offer.sdp, type=offer.type)
            answer = connection.get_answer()
            if answer is None:
                raise ValueError("the offer produced no answer")
        except BaseException:
            await connection.pc.close()
            raise
        finally:
            self._opening -= 1
        peer = _Peer(connection, call_id)
        self._peers[connection.pc_id] = peer

        @connection.event_handler("closed")
        async def on_closed(_: SmallWebRTCConnection) -> None:
            self._forget(peer)

        self._arm(peer)
        return connection, answer

    def call_of(self, pc_id: str) -> UUID | None:
        peer = self._peers.get(pc_id)
        return None if peer is None else peer.call_id

    async def renegotiate(self, offer: WebRTCOffer) -> dict[str, str]:
        peer = self._peer(offer.pc_id)
        async with peer.lock:
            old = peer.connection.pc_id
            await peer.connection.renegotiate(sdp=offer.sdp, type=offer.type, restart_pc=offer.restart_pc or False)
            answer = peer.connection.get_answer()
            if answer is None:
                raise ValueError("the offer produced no answer")
            if peer.connection.pc_id != old:
                if self._peers.get(old) is peer:
                    del self._peers[old]
                    self._peers[peer.connection.pc_id] = peer
                self._arm(peer)
            return answer

    async def add_candidates(self, patch: IcePatch) -> None:
        peer = self._peer(patch.pc_id)
        parsed = []
        for item in patch.candidates:
            candidate = None
            if item.candidate:
                try:
                    candidate = candidate_from_sdp(item.candidate)
                except (AssertionError, ValueError, IndexError) as err:
                    raise ValueError(f"malformed ICE candidate {item.candidate!r}") from err
                candidate.sdpMid = item.sdp_mid
                candidate.sdpMLineIndex = item.sdp_mline_index
            parsed.append(candidate)
        async with peer.lock:
            for candidate in parsed:
                await peer.connection.add_ice_candidate(candidate)

    async def close(self, pc_id: str) -> None:
        peer = self._peers.get(pc_id)
        if peer is not None:
            await self._close(peer)

    async def close_all(self) -> None:
        for peer in {id(peer): peer for peer in self._peers.values()}.values():
            await self._close(peer)

    async def _close(self, peer: _Peer) -> None:
        self._forget(peer)
        try:
            await peer.connection.disconnect()
        except Exception:
            logger.exception("webrtc_peer_disconnect_failed", call_id=str(peer.call_id))
            with contextlib.suppress(Exception):
                await peer.connection.pc.close()

    def _peer(self, pc_id: str | None) -> _Peer:
        peer = None if pc_id is None else self._peers.get(pc_id)
        if peer is None:
            raise LookupError(f"no browser peer {pc_id!r} on this replica")
        return peer

    def _forget(self, peer: _Peer) -> None:
        for pc_id in [key for key, value in self._peers.items() if value is peer]:
            del self._peers[pc_id]
        if peer.watchdog is not None and peer.watchdog is not asyncio.current_task():
            peer.watchdog.cancel()

    def _arm(self, peer: _Peer) -> None:
        if peer.watchdog is not None:
            peer.watchdog.cancel()
        peer.watchdog = asyncio.create_task(self._watch(peer))

    async def _watch(self, peer: _Peer) -> None:
        await asyncio.sleep(self.connect_timeout_s)
        if peer.connection.pc.connectionState != "connected":
            logger.info("webrtc_peer_not_connected", call_id=str(peer.call_id), timeout_s=self.connect_timeout_s)
            await self._close(peer)
