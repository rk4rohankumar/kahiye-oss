import asyncio
import base64
import json
import time
from collections.abc import AsyncIterator

import pytest
from golden import golden_events
from pipecat.frames.frames import CancelFrame, EndFrame, InputAudioRawFrame, InterruptionFrame, TTSAudioRawFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.workers.runner import WorkerRunner
from pipecat_strict import PIPECAT_STRICT
from structlog.testing import capture_logs

from kahiye.engine.media import BARGE_IN_AGE_MS, FakeMedia, KahiyePlivoSerializer, plivo_media_frame
from kahiye.telephony.base import StreamStart

pytestmark = PIPECAT_STRICT
START = StreamStart(
    "00000000-0000-4000-8000-000000000001", "11111111-1111-4111-8111-111111111101", "0", "audio/x-mulaw", 8000
)
AUDIO = TTSAudioRawFrame(b"\x40\x00\xc0\xff" * 80, 8000, 1)


async def test_serializer_never_auto_hangs_up():
    serializer = KahiyePlivoSerializer(START)
    assert serializer._params.auto_hang_up is False
    assert await serializer.serialize(EndFrame()) is None
    assert await serializer.serialize(CancelFrame()) is None


async def test_serializer_stamps_clear_audio_with_bot_audio_age():
    serializer = KahiyePlivoSerializer(START)
    with capture_logs() as logs:
        assert json.loads(await serializer.serialize(InterruptionFrame()) or "") == {
            "event": "clearAudio",
            "streamId": START.stream_id,
        }
        await serializer.serialize(AUDIO)
        await serializer.serialize(InterruptionFrame())
        await asyncio.sleep(BARGE_IN_AGE_MS / 1000 + 0.05)
        await serializer.serialize(InterruptionFrame())
    assert [log["event"] for log in logs] == ["clear_audio"] * 3
    assert [log["barge_in"] for log in logs] == [False, True, False]
    assert logs[0]["bot_audio_age_ms"] is None
    assert logs[1]["bot_audio_age_ms"] < BARGE_IN_AGE_MS <= logs[2]["bot_audio_age_ms"]
    assert serializer.barge_ins == 1


async def test_a_held_clip_keeps_its_audio_only_when_the_profile_asks():
    held = [True]
    keeping = KahiyePlivoSerializer(START, holding=lambda: held[0])
    assert await keeping.serialize(InterruptionFrame()) is None
    assert keeping.barge_ins == 0
    held[0] = False
    assert json.loads(await keeping.serialize(InterruptionFrame()) or "")["event"] == "clearAudio"
    default = KahiyePlivoSerializer(START)
    assert json.loads(await default.serialize(InterruptionFrame()) or "")["event"] == "clearAudio"


async def test_every_clear_audio_writes_a_barge_in_event():
    serializer, events = KahiyePlivoSerializer(START), []
    serializer.emit = lambda kind, payload: events.append((kind, payload))
    await serializer.serialize(InterruptionFrame())
    await serializer.serialize(AUDIO)
    await serializer.serialize(InterruptionFrame())
    serializer.holding = lambda: True
    assert await serializer.serialize(InterruptionFrame()) is None
    assert [(kind, payload["counted"]) for kind, payload in events] == [("barge_in", False), ("barge_in", True)]
    assert events[0][1]["bot_audio_age_ms"] is None
    assert events[1][1]["bot_audio_age_ms"] < BARGE_IN_AGE_MS


async def test_media_rate_p5_and_the_low_rate_event():
    serializer, events = KahiyePlivoSerializer(START), []
    serializer.emit = lambda kind, payload: events.append((kind, payload))
    for second, rate in enumerate([50] * 4 + [19] * 3):
        for n in range(rate):
            serializer.count_media(100.0 + second + n / rate)
    serializer.count_media(107.0)
    assert serializer.media_counts == [50] * 4 + [19] * 3 + [1]
    assert events == [("media_rate_low", {"at_s": 4, "count": 19})]
    assert serializer.media_in_per_s_p5 == 19
    steady = KahiyePlivoSerializer(START)
    for n in range(150):
        steady.count_media(5.0 + n / 50)
    assert (steady.media_counts, steady.media_in_per_s_p5) == ([50, 50, 50], 50)
    assert KahiyePlivoSerializer(START).media_in_per_s_p5 is None


async def test_every_inbound_media_message_is_counted_even_while_the_resampler_buffers():
    serializer = KahiyePlivoSerializer(START)
    serializer._sample_rate = 16000
    frames = [await serializer.deserialize(plivo_media_frame(START.stream_id, n, b"\xff" * 160, 0)) for n in range(3)]
    await serializer.deserialize(json.dumps({"event": "dtmf", "dtmf": {"digit": "1"}}))
    await serializer.deserialize("not json")
    assert None in frames
    assert serializer.media_counts == [3]


async def test_serializer_records_the_first_play_audio_time():
    serializer = KahiyePlivoSerializer(START)
    assert serializer.first_play_at is None
    message = json.loads(await serializer.serialize(AUDIO) or "")
    assert (message["event"], message["streamId"], message["media"]["sampleRate"]) == (
        "playAudio",
        START.stream_id,
        8000,
    )
    first = serializer.first_play_at
    assert first is not None and abs(first - time.time()) < 1
    await asyncio.sleep(0.02)
    await serializer.serialize(AUDIO)
    assert serializer.first_play_at == first


async def test_fake_media_speaks_the_golden_frame_shape():
    golden = next(json.loads(e["raw"]) for e in golden_events("ws_in") if '"event":"media"' in e["raw"])
    ours = json.loads(plivo_media_frame(START.stream_id, 7, b"\xff" * 160, 1790497280028))
    assert ours.keys() == golden.keys() and ours["media"].keys() == golden["media"].keys()
    assert (ours["sequenceNumber"], ours["media"]["chunk"], ours["media"]["timestamp"]) == (7, 7, "1790497280028")
    assert base64.b64decode(ours["media"]["payload"]) == b"\xff" * 160
    serializer = KahiyePlivoSerializer(START)
    serializer._sample_rate = 8000
    frame = await serializer.deserialize(plivo_media_frame(START.stream_id, 1, b"\xff" * 160, 0))
    assert isinstance(frame, InputAudioRawFrame) and len(frame.audio) == 320


async def test_fake_media_paces_20ms_frames():
    media = await FakeMedia.create(START)
    began = time.monotonic()
    await media.send_silence(0.2)
    assert 0.18 <= time.monotonic() - began < 0.4
    assert media.inbox.qsize() == 10 and media.seq == 10


@pytest.fixture
async def running() -> AsyncIterator[tuple[FakeMedia, PipelineWorker, asyncio.Event]]:
    media = await FakeMedia.create(START)
    transport = media.transport()
    worker = PipelineWorker(
        Pipeline([transport.input(), transport.output()]),
        params=PipelineParams(audio_in_sample_rate=16000, audio_out_sample_rate=8000),
        enable_rtvi=False,
    )
    runner = WorkerRunner(handle_sigint=False)
    disconnected = asyncio.Event()

    @transport.event_handler("on_client_disconnected")
    async def on_disconnected(_, websocket) -> None:
        disconnected.set()
        await runner.cancel()

    await runner.add_workers(worker)
    task = asyncio.create_task(runner.run())
    yield media, worker, disconnected
    await asyncio.wait_for(task, 5)


async def test_fake_media_collects_play_and_clear_audio(running):
    media, worker, _ = running
    await asyncio.sleep(0.2)
    await worker.queue_frames([AUDIO, AUDIO])
    await asyncio.sleep(0.2)
    await worker.queue_frame(InterruptionFrame())
    await asyncio.sleep(0.1)
    await media.disconnect()
    assert [event["event"] for event in media.sent][-1] == "clearAudio"
    assert {event["streamId"] for event in media.sent} == {START.stream_id}
    assert len(media.events("playAudio")) >= 1


async def test_fake_media_disconnect_ends_the_receive_loop(running):
    media, _, disconnected = running
    await media.send_silence(0.1)
    await media.disconnect()
    await asyncio.wait_for(disconnected.wait(), 2)
