import asyncio
import base64
import json
import re
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from itertools import cycle
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import psycopg
import respx
from factories import PLIVO_AUTH_ID, worker_app
from golden import golden_events
from plivo_forms import (
    PLIVO_TOKEN,
    answer_form,
    hangup_form,
    outbound_answer_form,
    outbound_hangup_form,
    sign_post,
    sign_upgrade,
    stream_status_form,
)
from sqlalchemy import select
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed
from websockets.typing import Subprotocol

from kahiye.audio import FakeSpeech
from kahiye.contracts import Locale, Voice
from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call, CallEvent, CallTurn
from kahiye.core.settings import Settings
from kahiye.engine.media import plivo_media_frame
from kahiye.engine.socket import WS_SIGNED_SCHEME
from kahiye.jobs.deps import open_job_deps

VOICE_BASE = "https://voice.example.test"
MAKE_CALL = f"https://api.plivo.com/v1/Account/{PLIVO_AUTH_ID}/Call/"
REQUEST_UUIDS = [f"22222222-2222-4222-8222-2222222222{n:02d}" for n in range(1, 25)]
FRAME_BYTES = 160
FRAME_S = 0.02
SILENCE = b"\xff" * FRAME_BYTES
STREAM = re.compile(r'statusCallbackUrl="([^"]+)"[^>]*>(wss://[^<]+)</Stream>')
CLIPS = Path(__file__).parents[2] / "fixtures" / "audio"
BRIEF_BYTES = 4000


class BriefSpeech(FakeSpeech):
    async def synthesise(self, text: str, locale: Locale, voice: Voice) -> bytes:
        return (await super().synthesise(text, locale, voice))[:BRIEF_BYTES]


class MakeCalls:
    def __init__(self, router: respx.MockRouter):
        self.placed: list[dict[str, Any]] = []
        self.route = router.post(MAKE_CALL).mock(side_effect=self._accept)

    def _accept(self, request: httpx.Request) -> httpx.Response:
        self.placed.append(json.loads(request.content))
        accepted = {
            "api_id": str(uuid.uuid4()),
            "message": "call fired",
            "request_uuid": REQUEST_UUIDS[len(self.placed) - 1],
        }
        return httpx.Response(201, json=accepted)


class SimSocket:
    def __init__(self, ws: ClientConnection):
        self.ws = ws
        self.stream_id = str(uuid.uuid4())
        self.received: list[dict[str, Any]] = []
        self.seq = 0
        self._speech: deque[bytes] = deque()
        self._spoken = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []

    async def send_start(self, call_uuid: str) -> None:
        message = json.loads(golden_events("ws_start")[0]["raw"])
        message["start"] |= {"callId": call_uuid, "streamId": self.stream_id}
        await self.ws.send(json.dumps(message, separators=(",", ":")))
        self._tasks = [asyncio.create_task(self._stream()), asyncio.create_task(self._receive())]

    async def send_audio(self, ulaw: bytes) -> None:
        self._spoken.clear()
        chunks = (ulaw[i : i + FRAME_BYTES].ljust(FRAME_BYTES, b"\xff") for i in range(0, len(ulaw), FRAME_BYTES))
        self._speech.extend(chunks)
        await self._spoken.wait()

    async def send_silence(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    def events(self, name: str) -> list[dict[str, Any]]:
        return [message for message in self.received if message.get("event") == name]

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.ws.close()

    def _next_seq(self) -> int:
        self.seq += 1
        return self.seq

    async def _stream(self) -> None:
        began, frames = time.monotonic(), 0
        try:
            while True:
                chunk = self._speech.popleft() if self._speech else SILENCE
                if not self._speech:
                    self._spoken.set()
                frames += 1
                frame = plivo_media_frame(self.stream_id, self._next_seq(), chunk, round(time.time() * 1000))
                await self.ws.send(frame)
                await asyncio.sleep(max(0.0, began + frames * FRAME_S - time.monotonic()))
        except ConnectionClosed:
            self._spoken.set()

    async def _receive(self) -> None:
        try:
            async for text in self.ws:
                message = json.loads(text)
                self.received.append(message)
                if message.get("event") == "clearAudio":
                    cleared = {"sequenceNumber": self._next_seq(), "streamId": self.stream_id, "event": "clearedAudio"}
                    await self.ws.send(json.dumps(cleared))
        except ConnectionClosed:
            pass


class PlivoSim:
    def __init__(self, ports: Mapping[str, int], voice_base: str = VOICE_BASE, token: str = PLIVO_TOKEN):
        self.ports, self.voice_base, self.token = dict(ports), voice_base, token
        self._webhook_ports = cycle(self.ports.values())
        self.http = httpx.AsyncClient(timeout=10.0)

    async def _post(self, url: str, form: dict[str, str], *, via: str | None = None) -> httpx.Response:
        path = urlsplit(url).path
        headers = sign_post(self.voice_base + path, form, token=self.token)
        port = self.ports[via] if via else next(self._webhook_ports)
        return await self.http.post(f"http://127.0.0.1:{port}{path}", data=form, headers=headers)

    async def answer(self, call_uuid: str, **form: str) -> httpx.Response:
        return await self._post("/plivo/answer", answer_form(call_uuid, **form))

    async def answer_outbound(
        self, answer_url: str, call_uuid: str, *, request_uuid: str, via: str | None = None
    ) -> httpx.Response:
        return await self._post(answer_url, outbound_answer_form(call_uuid, request_uuid=request_uuid), via=via)

    def stream_url(self, xml: str) -> tuple[str, str]:
        match = STREAM.search(xml)
        assert match is not None, xml
        path = urlsplit(match[2]).path
        return path.split("/")[3], path

    def status_callback_url(self, xml: str) -> str:
        match = STREAM.search(xml)
        assert match is not None, xml
        return match[1]

    async def connect(self, path: str, *, via: str | None = None) -> SimSocket:
        port = self.ports[via or path.split("/")[3]]
        headers = sign_upgrade(self.voice_base.replace("https", WS_SIGNED_SCHEME, 1) + path, token=self.token)
        ws = await connect(
            f"ws://127.0.0.1:{port}{path}",
            additional_headers=headers,
            subprotocols=[Subprotocol("audio.drachtio.org")],
            open_timeout=5,
        )
        return SimSocket(ws)

    async def stream_status(self, url: str, event: str, *, call_uuid: str, stream_id: str) -> httpx.Response:
        return await self._post(url, stream_status_form(call_uuid, stream_id, Event=event, status_callback_url=url))

    async def hangup(self, call_uuid: str, **form: str) -> httpx.Response:
        return await self._post("/plivo/hangup", hangup_form(call_uuid, **form))

    async def hangup_outbound(self, hangup_url: str, call_uuid: str, **form: Any) -> httpx.Response:
        return await self._post(hangup_url, outbound_hangup_form(call_uuid, **form))

    async def aclose(self) -> None:
        await self.http.aclose()


async def until(check: Callable[[], Awaitable[bool]]) -> None:
    for _ in range(200):
        if await check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("not true within 10 s")


def clip(name: str) -> bytes:
    return (CLIPS / f"{name}.ulaw").read_bytes()


def playaudio_bytes(events: list[dict[str, Any]]) -> bytes:
    return b"".join(base64.b64decode(event["media"]["payload"]) for event in events)


async def say(sock: SimSocket, name: str) -> None:
    await sock.send_audio(clip(name))
    await sock.send_silence(0.8)


async def until_playing(sock: SimSocket, after: int) -> None:
    async with asyncio.timeout(5):
        while len(sock.events("playAudio")) <= after:
            await sock.send_silence(0.05)


async def until_quiet(sock: SimSocket, quiet_s: float = 0.6) -> None:
    count = -1
    async with asyncio.timeout(15):
        while count != len(sock.events("playAudio")):
            count = len(sock.events("playAudio"))
            await sock.send_silence(quiet_s)


async def the_call(engine, tenant: Any) -> Any:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        return (await conn.execute(select(Call))).one_or_none()


async def until_row(engine, tenant: Any, check: Callable[[Any], bool]) -> Any:
    async def done() -> bool:
        row = await the_call(engine, tenant)
        return row is not None and check(row)

    await until(done)
    return await the_call(engine, tenant)


async def events(engine, tenant: Any) -> list[tuple[str, dict[str, Any]]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        rows = await conn.execute(select(CallEvent.type, CallEvent.payload).order_by(CallEvent.seq))
        return [(kind, payload) for kind, payload in rows]


async def turns(engine, tenant: Any) -> list[tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        query = select(CallTurn.role, CallTurn.source, CallTurn.spoken_text, CallTurn.interrupted)
        return [tuple(row) for row in await conn.execute(query.order_by(CallTurn.seq))]


def slots(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute("select replica_id, release_reason from app.engine_slots").fetchall()


def jobs(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute("select task_name, status from procrastinate_jobs order by id").fetchall()


async def run_worker(pg, queue: str, settings: Settings | None = None) -> None:
    settings = settings or Settings.model_validate(
        {
            "env": "test",
            "provider_mode": "fake",
            "database_url": pg.app_rw_dsn,
            "dev_kms_key": base64.b64encode(bytes(range(32))).decode(),
        }
    )
    worker = worker_app(pg.app_rw_dsn)
    async with worker.open_async(), open_job_deps(settings, worker) as deps:
        await worker.run_worker_async(
            queues=[queue], wait=False, install_signal_handlers=False, additional_context={"deps": deps}
        )
