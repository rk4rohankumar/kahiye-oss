import asyncio
import math
import uuid
from collections.abc import AsyncIterator

import numpy as np
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection
from pipecat.frames.frames import InputAudioRawFrame, OutputAudioRawFrame
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCCallbacks, SmallWebRTCClient
from pipecat_strict import PIPECAT_STRICT

from kahiye.contracts.webrtc import IceCandidateIn, IcePatch, WebRTCOffer
from kahiye.engine.media import (
    KahiyeWebRTCClient,
    PeerLimitReached,
    WebRTCMedia,
    WebRTCMeter,
    WebRTCPeers,
)

pytestmark = PIPECAT_STRICT
RATE = 16000
CALL = uuid.UUID("00000000-0000-4000-8000-0000000000c1")
NO_ICE = "v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 0\r\n"


async def nothing(*args: object) -> None:
    pass


CALLBACKS = SmallWebRTCCallbacks(on_app_message=nothing, on_client_connected=nothing, on_client_disconnected=nothing)


def tone(freq: float) -> bytes:
    t = np.arange(RATE // 50) / RATE
    return (0.5 * 32767 * np.sin(2 * math.pi * freq * t)).astype(np.int16).tobytes()


def rms(pcm: bytes) -> float:
    return float(np.sqrt(np.mean(np.frombuffer(pcm, dtype=np.int16).astype(np.float64) ** 2)))


@pytest.fixture
async def connection() -> AsyncIterator[SmallWebRTCConnection]:
    conn = SmallWebRTCConnection()
    yield conn
    await conn.pc.close()


async def forgotten(peers: WebRTCPeers, pc_id: str) -> None:
    for _ in range(200):
        if peers.call_of(pc_id) is None:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"{pc_id} is still bound")


async def client_offer() -> tuple[RTCPeerConnection, WebRTCOffer]:
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    pc.addTransceiver("audio", direction="sendrecv")
    pc.createDataChannel("chat")
    await pc.setLocalDescription(await pc.createOffer())
    return pc, WebRTCOffer(sdp=pc.localDescription.sdp, type="offer")


async def test_webrtc_transport_uses_the_kahiye_client(connection: SmallWebRTCConnection):
    media = WebRTCMedia(connection, narrowband=True, meter=WebRTCMeter())
    client = media.transport()._client
    assert type(client) is KahiyeWebRTCClient
    assert client.narrowband is True and client.meter is media.meter
    assert media.transport()._client is not client


async def test_webrtc_meter_reports_no_plivo_measures():
    meter = WebRTCMeter()
    assert (meter.ending, meter.holding(), meter.barge_ins, meter.first_play_at, meter.media_in_per_s_p5) == (
        False,
        False,
        None,
        None,
        None,
    )
    assert meter.emit("anything", {}) is None


async def test_client_narrows_input_only_when_asked(connection: SmallWebRTCConnection, monkeypatch: pytest.MonkeyPatch):
    async def parent(self: SmallWebRTCClient) -> AsyncIterator[InputAudioRawFrame]:
        for _ in range(50):
            yield InputAudioRawFrame(audio=tone(6000), sample_rate=RATE, num_channels=1)

    monkeypatch.setattr(SmallWebRTCClient, "read_audio_frame", parent)

    async def read(narrowband: bool) -> list[InputAudioRawFrame]:
        client = KahiyeWebRTCClient(connection, CALLBACKS, narrowband=narrowband, meter=WebRTCMeter())
        return [frame async for frame in client.read_audio_frame()]

    wide, narrow = await read(False), await read(True)
    assert [frame.audio for frame in wide] == [tone(6000)] * 50
    assert narrow and all(frame.audio for frame in narrow)
    assert 50 * len(tone(6000)) - len(b"".join(frame.audio for frame in narrow)) <= 0.2 * RATE * 2
    assert all(type(f) is InputAudioRawFrame and (f.sample_rate, f.num_channels) == (RATE, 1) for f in narrow)
    assert rms(b"".join(frame.audio for frame in narrow)) < 0.05 * rms(tone(6000))


async def test_first_written_frame_stamps_first_play(
    connection: SmallWebRTCConnection, monkeypatch: pytest.MonkeyPatch
):
    written: list[bytes] = []

    async def parent(self: SmallWebRTCClient, frame: OutputAudioRawFrame) -> bool:
        written.append(frame.audio)
        return True

    monkeypatch.setattr(SmallWebRTCClient, "write_audio_frame", parent)
    monkeypatch.setattr(SmallWebRTCClient, "_can_send", lambda self: True)
    quiet = (np.full(160, 300, dtype=np.int16)).tobytes()
    meter = WebRTCMeter()
    client = KahiyeWebRTCClient(connection, CALLBACKS, narrowband=True, meter=meter)
    assert meter.first_play_at is None
    assert await client.write_audio_frame(OutputAudioRawFrame(quiet, 8000, 1))
    first = meter.first_play_at
    assert first is not None
    await client.write_audio_frame(OutputAudioRawFrame(quiet, 8000, 1))
    assert meter.first_play_at == first
    assert len(written) == 2 and all(len(audio) == len(quiet) for audio in written)
    assert written[0] != quiet

    wide = KahiyeWebRTCClient(connection, CALLBACKS, narrowband=False, meter=WebRTCMeter())
    await wide.write_audio_frame(OutputAudioRawFrame(quiet, 8000, 1))
    assert written[-1] == quiet


async def test_unsent_frame_does_not_stamp_first_play(connection: SmallWebRTCConnection):
    meter = WebRTCMeter()
    client = KahiyeWebRTCClient(connection, CALLBACKS, narrowband=False, meter=meter)
    assert not await client.write_audio_frame(OutputAudioRawFrame(b"\x00\x00" * 160, 8000, 1))
    assert meter.first_play_at is None


async def test_peers_bind_pc_to_call_and_forget_on_close():
    peers, (pc, offer) = WebRTCPeers(), await client_offer()
    try:
        connection, answer = await peers.open(offer, call_id=CALL, ice_servers=[])
        assert answer["type"] == "answer" and answer["pc_id"] == connection.pc_id
        assert peers.call_of(connection.pc_id) == CALL and len(peers) == 1
        await peers.close(connection.pc_id)
        assert peers.call_of(connection.pc_id) is None and len(peers) == 0
        assert connection.pc.connectionState == "closed"
        await peers.close(connection.pc_id)
    finally:
        await pc.close()


async def test_peers_forget_a_connection_that_closes_itself():
    peers, (pc, offer) = WebRTCPeers(), await client_offer()
    try:
        connection, _ = await peers.open(offer, call_id=CALL, ice_servers=[])
        await connection.pc.close()
        await forgotten(peers, connection.pc_id)
        assert len(peers) == 0
    finally:
        await pc.close()


async def test_peers_close_a_peer_that_never_connects():
    peers, (pc, offer) = WebRTCPeers(connect_timeout_s=0.2), await client_offer()
    try:
        connection, _ = await peers.open(offer, call_id=CALL, ice_servers=[])
        await forgotten(peers, connection.pc_id)
        assert connection.pc.connectionState == "closed" and len(peers) == 0
    finally:
        await pc.close()


async def test_peers_are_bounded_under_concurrent_offers():
    peers = WebRTCPeers(limit=2)
    offers = [await client_offer() for _ in range(4)]
    try:
        results = await asyncio.gather(
            *(peers.open(offer, call_id=uuid.uuid4(), ice_servers=[]) for _, offer in offers),
            return_exceptions=True,
        )
        opened = [result for result in results if isinstance(result, tuple)]
        assert len(opened) == 2 and len(peers) == 2
        assert sum(isinstance(result, PeerLimitReached) for result in results) == 2
        await peers.close(opened[0][0].pc_id)
        pc, offer = await client_offer()
        offers.append((pc, offer))
        connection, _ = await peers.open(offer, call_id=CALL, ice_servers=[])
        assert peers.call_of(connection.pc_id) == CALL and len(peers) == 2
        await peers.close_all()
        assert len(peers) == 0
    finally:
        for pc, _ in offers:
            await pc.close()


async def test_a_bad_offer_leaves_no_peer():
    peers = WebRTCPeers(limit=1)
    with pytest.raises(ValueError):
        await peers.open(WebRTCOffer(sdp=NO_ICE, type="offer"), call_id=CALL, ice_servers=[])
    assert len(peers) == 0
    pc, offer = await client_offer()
    try:
        connection, _ = await peers.open(offer, call_id=CALL, ice_servers=[])
        await peers.close(connection.pc_id)
    finally:
        await pc.close()


async def test_renegotiate_unknown_pc_raises_lookup_error():
    peers = WebRTCPeers()
    with pytest.raises(LookupError):
        await peers.renegotiate(WebRTCOffer(sdp="v=0", type="offer", pc_id="SmallWebRTCConnection#9-nope"))
    with pytest.raises(LookupError):
        await peers.renegotiate(WebRTCOffer(sdp="v=0", type="offer"))
    with pytest.raises(LookupError):
        await peers.add_candidates(IcePatch(pc_id="nope", candidates=[]))


async def test_renegotiate_and_candidates_reach_the_bound_peer():
    peers, (pc, offer) = WebRTCPeers(), await client_offer()
    pc2, offer2 = await client_offer()
    try:
        connection, answer = await peers.open(offer, call_id=CALL, ice_servers=[])
        pc_id = answer["pc_id"]
        again = await peers.renegotiate(offer2.model_copy(update={"pc_id": pc_id}))
        assert again["type"] == "answer" and again["pc_id"] == pc_id and peers.call_of(pc_id) == CALL
        restarted = await peers.renegotiate(offer2.model_copy(update={"pc_id": pc_id, "restart_pc": True}))
        assert restarted["pc_id"] != pc_id and connection.pc_id == restarted["pc_id"]
        assert peers.call_of(restarted["pc_id"]) == CALL and peers.call_of(pc_id) is None and len(peers) == 1
        host = next(line for line in pc.localDescription.sdp.splitlines() if line.startswith("a=candidate:"))
        candidates = [
            IceCandidateIn(candidate=host.removeprefix("a="), sdp_mid="0", sdp_mline_index=0),
            IceCandidateIn(candidate="", sdp_mid="0", sdp_mline_index=0),
        ]
        await peers.add_candidates(IcePatch(pc_id=restarted["pc_id"], candidates=candidates))
        await peers.close(restarted["pc_id"])
        assert len(peers) == 0
    finally:
        await pc.close()
        await pc2.close()


@pytest.mark.parametrize("bad", ["candidate:1 1 udp", "candidate:1 x udp 1 127.0.0.1 9 typ host"])
async def test_a_malformed_candidate_applies_none_of_the_patch(monkeypatch, bad):
    peers, (pc, offer) = WebRTCPeers(), await client_offer()
    try:
        connection, answer = await peers.open(offer, call_id=CALL, ice_servers=[])
        applied: list[object] = []

        async def record(candidate: object) -> None:
            applied.append(candidate)

        monkeypatch.setattr(connection, "add_ice_candidate", record)
        host = next(line for line in pc.localDescription.sdp.splitlines() if line.startswith("a=candidate:"))
        candidates = [
            IceCandidateIn(candidate=host.removeprefix("a="), sdp_mid="0", sdp_mline_index=0),
            IceCandidateIn(candidate=bad, sdp_mid="0", sdp_mline_index=0),
        ]
        with pytest.raises(ValueError):
            await peers.add_candidates(IcePatch(pc_id=answer["pc_id"], candidates=candidates))
        assert applied == []
        await peers.close(answer["pc_id"])
    finally:
        await pc.close()


async def test_unsent_narrowband_frame_is_not_companded(connection: SmallWebRTCConnection):
    client = KahiyeWebRTCClient(connection, CALLBACKS, narrowband=True, meter=WebRTCMeter())
    assert not await client.write_audio_frame(OutputAudioRawFrame(b"\x00\x00" * 160, 8000, 1))
    assert client._narrow_out is None


async def test_a_restart_rearms_the_connect_watchdog():
    peers, (pc, offer) = WebRTCPeers(connect_timeout_s=0.4), await client_offer()
    pc2, offer2 = await client_offer()
    try:
        connection, answer = await peers.open(offer, call_id=CALL, ice_servers=[])
        first = peers._peers[answer["pc_id"]].watchdog
        await asyncio.sleep(0.25)
        restarted = await peers.renegotiate(offer2.model_copy(update={"pc_id": answer["pc_id"], "restart_pc": True}))
        assert restarted["pc_id"] != answer["pc_id"]
        await asyncio.sleep(0)
        assert first is not None and first.cancelled()
        await asyncio.sleep(0.25)
        assert peers.call_of(restarted["pc_id"]) == CALL
        await forgotten(peers, restarted["pc_id"])
        assert connection.pc.connectionState == "closed"
    finally:
        await pc.close()
        await pc2.close()


async def test_the_watchdog_closes_its_peer_even_when_the_pc_id_moved():
    peers, (pc, offer) = WebRTCPeers(connect_timeout_s=0.2), await client_offer()
    try:
        connection, answer = await peers.open(offer, call_id=CALL, ice_servers=[])
        peers._peers["stale-id"] = peers._peers.pop(answer["pc_id"])
        for _ in range(100):
            if connection.pc.connectionState == "closed":
                break
            await asyncio.sleep(0.01)
        assert connection.pc.connectionState == "closed" and len(peers) == 0
    finally:
        await pc.close()


async def test_a_failing_disconnect_does_not_skip_the_other_peers(monkeypatch: pytest.MonkeyPatch):
    peers = WebRTCPeers()
    offers = [await client_offer() for _ in range(3)]
    try:
        opened = [await peers.open(offer, call_id=uuid.uuid4(), ice_servers=[]) for _, offer in offers]
        broken = opened[0][0]

        async def boom() -> None:
            raise RuntimeError("disconnect failed")

        monkeypatch.setattr(broken, "disconnect", boom)
        await peers.close_all()
        assert len(peers) == 0
        assert [connection.pc.connectionState for connection, _ in opened] == ["closed"] * 3
        pc, offer = await client_offer()
        offers.append((pc, offer))
        connection, _ = await peers.open(offer, call_id=CALL, ice_servers=[])
        monkeypatch.setattr(connection, "disconnect", boom)
        await peers.close(connection.pc_id)
        assert connection.pc.connectionState == "closed" and len(peers) == 0
    finally:
        for pc, _ in offers:
            await pc.close()
