import asyncio
import json

import pytest
from call_driver import START
from compile_fixtures import compile_inputs
from pipecat.frames.frames import InputAudioRawFrame, TranscriptionFrame
from pipecat.pipeline.service_switcher import ServiceSwitcher
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService
from pipecat.services.websocket_service import WebsocketService
from pipecat.tests.utils import SleepFrame, run_test
from pipecat_strict import PIPECAT_STRICT
from sarvam_sim import drain, sarvam_server, send
from structlog.testing import capture_logs
from websockets.asyncio.server import ServerConnection

from kahiye.compiler import compile_call
from kahiye.core.settings import Settings
from kahiye.engine import pipeline
from kahiye.engine.media import FakeMedia
from kahiye.engine.pipeline import CallHooks, KahiyeSarvamSTT, LiveProviders, build_call
from kahiye.engine.record import CallRecord

pytestmark = PIPECAT_STRICT
CHUNK = InputAudioRawFrame(bytes(640), 16000, 1)


@pytest.fixture(autouse=True)
def fast_clocks(monkeypatch):
    monkeypatch.setattr(pipeline, "STT_RECONNECT_BACKOFF_S", (0.05, 0.1))
    monkeypatch.setattr(pipeline, "STT_STALL_S", 0.6)
    monkeypatch.setattr(pipeline, "STT_KEEPALIVE_INTERVAL_S", 0.3)


def sarvam(url: str, reconnects: list[tuple[int, str]]) -> KahiyeSarvamSTT:
    stt = KahiyeSarvamSTT(api_key="test", base_url=url, sample_rate=16000, enable_eager_end_of_turn=False)
    stt.on_reconnect = lambda attempt, cause: reconnects.append((attempt, cause))
    return stt


def audio(seconds: float) -> list:
    return [frame for _ in range(round(seconds / 0.1)) for frame in (CHUNK, SleepFrame(0.1))]


async def test_a_dropped_socket_reconnects_twice_then_goes_unusable():
    opened: list[int] = []

    async def close_at_once(socket: ServerConnection) -> None:
        opened.append(1)
        await socket.close(1011, "upstream error")

    reconnects: list[tuple[int, str]] = []
    async with sarvam_server(close_at_once) as url:
        stt = sarvam(url, reconnects)
        await run_test(stt, frames_to_send=[SleepFrame(0.8)])
    assert (len(opened), reconnects, stt.is_usable) == (3, [(1, "closed"), (2, "closed")], False)


async def test_each_drop_logs_the_close_code_and_reason():
    async def close_at_once(socket: ServerConnection) -> None:
        await socket.close(1011, "upstream error")

    reconnects: list[tuple[int, str]] = []
    async with sarvam_server(close_at_once) as url:
        stt = sarvam(url, reconnects)
        with capture_logs() as logs:
            await run_test(stt, frames_to_send=[SleepFrame(0.8)])
    closed = [log for log in logs if log["event"] == "stt_socket_closed"]
    assert [(log["attempt"], log["cause"], log["code"], log["reason"]) for log in closed][:2] == [
        (1, "closed", 1011, "upstream error"),
        (2, "closed", 1011, "upstream error"),
    ]


async def test_a_successful_reconnect_keeps_the_service_usable():
    opened: list[int] = []

    async def drop_then_serve(socket: ServerConnection) -> None:
        opened.append(1)
        if len(opened) == 1:
            await socket.close(1011, "upstream error")
            return
        await send(socket, {"event": "transcript.final", "text": "haan ji"})
        await drain(socket)

    reconnects: list[tuple[int, str]] = []
    async with sarvam_server(drop_then_serve) as url:
        stt = sarvam(url, reconnects)
        down, _ = await run_test(stt, frames_to_send=[SleepFrame(0.6)])
    assert (len(opened), reconnects, stt.is_usable) == (2, [(1, "closed")], True)
    assert [frame.text for frame in down if isinstance(frame, TranscriptionFrame)] == ["haan ji"]


async def test_a_stalled_socket_is_treated_as_a_drop():
    opened: list[int] = []

    async def silent(socket: ServerConnection) -> None:
        opened.append(1)
        await drain(socket)

    reconnects: list[tuple[int, str]] = []
    async with sarvam_server(silent) as url:
        stt = sarvam(url, reconnects)
        await run_test(stt, frames_to_send=audio(1.2))
    assert reconnects[0] == (1, "stalled") and len(opened) >= 2


async def test_server_events_reset_the_stall_clock():
    async def partials(socket: ServerConnection) -> None:
        async def talk() -> None:
            while True:
                await send(socket, {"event": "transcript.partial", "text": "haan"})
                await asyncio.sleep(0.2)

        talker = asyncio.create_task(talk())
        try:
            await drain(socket)
        finally:
            talker.cancel()

    reconnects: list[tuple[int, str]] = []
    async with sarvam_server(partials) as url:
        stt = sarvam(url, reconnects)
        await run_test(stt, frames_to_send=audio(1.5))
    assert (reconnects, stt.is_usable) == ([], True)


async def test_a_quiet_socket_is_kept_alive_by_our_pings():
    pings: list[int] = []

    async def pong(socket: ServerConnection) -> None:
        async for message in socket:
            if json.loads(message).get("event") == "ping":
                pings.append(1)
                await send(socket, {"event": "pong"})

    reconnects: list[tuple[int, str]] = []
    async with sarvam_server(pong) as url:
        stt = sarvam(url, reconnects)
        await run_test(stt, frames_to_send=audio(1.5))
    assert reconnects == [] and len(pings) >= 2


async def test_a_socket_that_only_acknowledges_does_not_renew_the_reconnects():
    opened: list[int] = []

    async def begin_then_close(socket: ServerConnection) -> None:
        opened.append(1)
        await send(socket, {"event": "session.begin", "request_id": "r"})
        await socket.close(1011, "upstream error")

    reconnects: list[tuple[int, str]] = []
    async with sarvam_server(begin_then_close) as url:
        stt = sarvam(url, reconnects)
        await run_test(stt, frames_to_send=[SleepFrame(0.8)])
    assert (len(opened), reconnects, stt.is_usable) == (3, [(1, "closed"), (2, "closed")], False)


async def test_a_transcript_on_the_reopened_socket_renews_the_reconnects():
    opened: list[int] = []

    async def serve(socket: ServerConnection) -> None:
        opened.append(1)
        if len(opened) == 2:
            await send(socket, {"event": "transcript.final", "text": "haan ji"})
        if len(opened) < 4:
            await socket.close(1011, "upstream error")
            return
        await drain(socket)

    reconnects: list[tuple[int, str]] = []
    async with sarvam_server(serve) as url:
        stt = sarvam(url, reconnects)
        await run_test(stt, frames_to_send=[SleepFrame(0.8)])
    assert (len(opened), reconnects, stt.is_usable) == (4, [(1, "closed"), (1, "closed"), (2, "closed")], True)


async def test_no_stall_watcher_outlives_the_call():
    async def silent(socket: ServerConnection) -> None:
        await drain(socket)

    async with sarvam_server(silent) as url:
        stt = sarvam(url, [])
        await run_test(stt, frames_to_send=[SleepFrame(0.3)])
        await asyncio.sleep(0.1)
    watchers = [
        task
        for task in asyncio.all_tasks()
        if getattr(task.get_coro(), "__qualname__", "") == "KahiyeSarvamSTT._watch_stall"
    ]
    assert watchers == []


async def test_a_permanent_fault_skips_the_reconnects():
    opened: list[int] = []
    closing = asyncio.Event()

    async def close_on_cue(socket: ServerConnection) -> None:
        opened.append(1)
        await closing.wait()
        await socket.close(1011, "upstream error")

    async def fault_then_close(stt: KahiyeSarvamSTT) -> None:
        await asyncio.sleep(0.2)
        await stt.push_error("fault: stt_fail_after_s", force_treat_as_permanent=True)
        closing.set()

    reconnects: list[tuple[int, str]] = []
    async with sarvam_server(close_on_cue) as url:
        stt = sarvam(url, reconnects)
        task = asyncio.create_task(fault_then_close(stt))
        await run_test(stt, frames_to_send=[SleepFrame(0.6)])
        await task
    assert (len(opened), reconnects, stt.is_usable) == (1, [], False)


def test_private_sarvam_hooks_exist():
    for name in ("_connect_websocket", "_disconnect_websocket", "_receive_messages", "_complete_active_utterance"):
        assert name in vars(SarvamRealtimeSTTService), name
    for name in ("_handle_message", "_send_audio_chunk", "_send_json", "_receive_task_handler"):
        assert name in vars(SarvamRealtimeSTTService), name
    assert "_disconnecting" in vars(KahiyeSarvamSTT(api_key="test", enable_eager_end_of_turn=False))
    assert "_receive_task_handler" in vars(WebsocketService)


async def noop(*args: object) -> None:
    pass


async def test_live_stt_reconnects_are_recorded_as_events():
    settings = Settings.model_validate({"env": "test", "sarvam_api_key": "test", "anthropic_api_key": "test"})
    hooks = CallHooks(noop, lambda reason: None, lambda: None, lambda: None, noop, noop)
    record, media = CallRecord(started=0), await FakeMedia.create(START)
    handle = build_call(compile_call(compile_inputs()), media, LiveProviders(settings), record, hooks)
    [switcher] = [
        p
        for p in handle.pipeline.processors
        if isinstance(p, ServiceSwitcher) and isinstance(p.services[0], KahiyeSarvamSTT)
    ]
    [stt] = switcher.services
    assert isinstance(stt, KahiyeSarvamSTT) and stt.on_reconnect is not None
    stt.on_reconnect(1, "stalled")
    assert [(event.type, event.payload) for event in record.events] == [
        ("stt_reconnect", {"attempt": 1, "cause": "stalled"})
    ]


def failing_opens(stt: KahiyeSarvamSTT, fail_on: set[int]) -> list[int]:
    attempts: list[int] = []
    connect = stt._websocket_connect

    async def flaky(*args, **kwargs):
        attempts.append(1)
        if len(attempts) in fail_on:
            raise OSError("connection refused")
        return await connect(*args, **kwargs)

    stt._websocket_connect = flaky
    return attempts


async def test_a_reconnect_that_fails_to_open_is_retried():
    opened: list[int] = []

    async def drop_then_serve(socket: ServerConnection) -> None:
        opened.append(1)
        if len(opened) == 1:
            await socket.close(1011, "upstream error")
            return
        await send(socket, {"event": "transcript.final", "text": "haan ji"})
        await drain(socket)

    reconnects: list[tuple[int, str]] = []
    async with sarvam_server(drop_then_serve) as url:
        stt = sarvam(url, reconnects)
        attempts = failing_opens(stt, {2})
        down, _ = await run_test(stt, frames_to_send=[SleepFrame(0.8)])
    assert (len(attempts), len(opened), reconnects, stt.is_usable) == (3, 2, [(1, "closed"), (2, "closed")], True)
    assert [frame.text for frame in down if isinstance(frame, TranscriptionFrame)] == ["haan ji"]


async def test_reconnects_that_all_fail_to_open_leave_the_service_unusable():
    opened: list[int] = []

    async def close_at_once(socket: ServerConnection) -> None:
        opened.append(1)
        await socket.close(1011, "upstream error")

    reconnects: list[tuple[int, str]] = []
    async with sarvam_server(close_at_once) as url:
        stt = sarvam(url, reconnects)
        attempts = failing_opens(stt, {2, 3})
        await run_test(stt, frames_to_send=[SleepFrame(0.8)])
    assert (len(attempts), len(opened), reconnects, stt.is_usable) == (3, 1, [(1, "closed"), (2, "closed")], False)
