import io
import wave
from xml.etree import ElementTree

import pytest
from syrupy.assertion import SnapshotAssertion

from kahiye.audio.fallback import fallback_xml, wav_8k
from kahiye.core.settings import Settings
from kahiye.core.urls import voice_url
from kahiye.telephony.plivo.xml import busy_xml, hangup_xml, stream_xml, transfer_dial_xml

SETTINGS = Settings(env="test", voice_base_url="https://voice.example.test")


def test_inbound_stream_xml_snapshot(snapshot: SnapshotAssertion):
    ws_url = voice_url(SETTINGS, "/ws/plivo/local/v1.TOKEN.MAC", websocket=True)
    status_url = voice_url(SETTINGS, "/plivo/stream-status/v1.TOKEN.MAC")
    assert stream_xml(ws_url, status_url, 660) == snapshot


def test_busy_xml_snapshot(snapshot: SnapshotAssertion):
    assert busy_xml("+919000000003", "+919000000001") == snapshot


def test_transfer_dial_xml_snapshot(snapshot: SnapshotAssertion):
    assert transfer_dial_xml("+919000000001", "+919000000005") == snapshot


def test_busy_xml_snapshot_with_play(snapshot: SnapshotAssertion):
    assert busy_xml("+919000000003", "+919000000001", "https://media.example.test/plivo/media/v1.TOKEN.MAC") == snapshot


@pytest.mark.parametrize(
    "play_url",
    [None, "https://fallback.example.test/00000000-0000-4000-8000-000000000009/fallback/hi-IN.wav"],
    ids=["without-play", "with-play"],
)
def test_fallback_xml_snapshot(snapshot: SnapshotAssertion, play_url):
    assert fallback_xml(play_url=play_url, dial_e164="+919000000003", caller_id_e164="+919000000001") == snapshot


def test_wav_8k_is_mono_16_bit_8000_hz():
    with wave.open(io.BytesIO(wav_8k(b"\xff" * 800))) as reader:
        assert (reader.getnchannels(), reader.getsampwidth(), reader.getframerate(), reader.getnframes()) == (
            1,
            2,
            8000,
            800,
        )


def test_hangup_xml_snapshot(snapshot: SnapshotAssertion):
    assert hangup_xml() == snapshot


def test_stream_xml_escapes_urls():
    doc = stream_xml("wss://h.test/ws/a?x=1&y=2", "https://h.test/s?x=1&y=2", 660)
    assert "?x=1&amp;y=2</Stream>" in doc
    stream = ElementTree.fromstring(doc).find("Stream")
    assert stream is not None
    assert (stream.text, stream.get("statusCallbackUrl"), stream.get("streamTimeout")) == (
        "wss://h.test/ws/a?x=1&y=2",
        "https://h.test/s?x=1&y=2",
        "660",
    )
