import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

from pydantic import SecretStr
from structlog.testing import capture_logs

from kahiye.contracts import CompiledCall
from kahiye.core.settings import Settings
from kahiye.engine.fakes import FakeProviders, FakeScript
from kahiye.engine.media import FakeMedia
from kahiye.engine.pipeline import CallHandle, CallHooks, Providers, build_call
from kahiye.engine.record import CallRecord
from kahiye.engine.session import CallSession
from kahiye.engine.socket import ClaimedCall
from kahiye.telephony.base import CarrierCreds, StreamStart

CLIPS = Path(__file__).parents[2] / "fixtures" / "audio"
START = StreamStart(
    "00000000-0000-4000-8000-000000000001", "11111111-1111-4111-8111-111111111101", "0", "audio/x-mulaw", 8000
)


@dataclass
class Driven:
    handle: CallHandle
    media: FakeMedia
    record: CallRecord
    script: FakeScript
    ends: list[str] = field(default_factory=list)
    session: Any = None
    logs: list[Any] = field(default_factory=list)


def clip(name: str) -> bytes:
    return (CLIPS / f"{name}.ulaw").read_bytes()


async def drive(
    compiled: CompiledCall,
    script: FakeScript,
    caller: Callable[[Driven], Awaitable[None]],
    *,
    on_connected: Callable[[Driven], Awaitable[None]] | None = None,
    providers: Providers | None = None,
    cancel_on_degraded: bool = True,
) -> Driven:
    media, record = await FakeMedia.create(START), CallRecord(started=time.monotonic())
    ends: list[str] = []

    async def connected() -> None:
        await driven.handle.initialize_flow()
        if on_connected is not None:
            await on_connected(driven)

    async def filler() -> None:
        pass

    async def degraded(message: str) -> None:
        ends.append(f"provider_error: {message}")
        if cancel_on_degraded:
            await driven.handle.cancel()

    hooks = CallHooks(
        on_connected=connected,
        on_end_call=ends.append,
        on_disconnected=lambda: ends.append("callee_hangup"),
        on_idle=lambda: ends.append("silence"),
        on_degraded=degraded,
        play_filler=filler,
    )
    handle = build_call(compiled, media, providers or FakeProviders(script), record, hooks)
    driven = Driven(handle, media, record, script, ends)
    run = asyncio.create_task(handle.run())
    try:
        async with asyncio.timeout(20):
            await asyncio.gather(asyncio.shield(run), caller(driven))
    finally:
        if not run.done():
            await handle.hard_cancel()
            await run
    return driven


CREDS = CarrierCreds(UUID(int=3), "MAXXXXXXXXXXXXXXXXXX", "plivo-test-token", "https://api.plivo.com")
KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="
HMAC_KEY = SecretStr(KEY)
SETTINGS = Settings.model_validate(
    {"env": "test", "voice_base_url": "https://voice.example.test", "kahiye_token_key_1": KEY, "phone_hmac_key": KEY}
)


class Carrier:
    def __init__(self, *, fail: Exception | None = None, delay_s: float = 0.0):
        self.fail, self.delay_s = fail, delay_s
        self.transfers: list[str] = []
        self.stops: list[str] = []
        self.hangups: list[str] = []

    async def transfer(self, creds: CarrierCreds, carrier_call_id: str, xml_url: str) -> int:
        await asyncio.sleep(self.delay_s)
        if self.fail is not None:
            raise self.fail
        self.transfers.append(xml_url)
        return 202

    async def stop_stream(self, creds: CarrierCreds, carrier_call_id: str) -> None:
        self.stops.append(carrier_call_id)

    async def hangup(self, creds: CarrierCreds, carrier_call_id: str) -> None:
        self.hangups.append(carrier_call_id)


def session_deps(**fields: Any) -> Any:
    defaults = {
        "settings": SETTINGS,
        "db": None,
        "jobs": None,
        "adapter": Carrier(),
        "clock": lambda: datetime.now(UTC),
    }
    return SimpleNamespace(**defaults | fields)


async def drive_session(
    compiled: CompiledCall,
    script: FakeScript,
    caller: Callable[[Driven], Awaitable[None]],
    *,
    on_connected: Callable[[Driven], Awaitable[None]] | None = None,
    providers: Providers | None = None,
    deps: Any = None,
    opener: bool = False,
) -> Driven:
    media, now = await FakeMedia.create(START), datetime.now(UTC)
    call = ClaimedCall(
        UUID(int=1),
        UUID(int=2),
        START.call_id,
        compiled,
        CREDS,
        now,
        now,
        None,
        START,
        did_e164="+919000000001",
        caller_e164="+919000000002",
    )
    session = CallSession(cast(Any, deps or session_deps()), media, call)

    async def connected() -> None:
        if opener:
            if on_connected is not None:
                await on_connected(driven)
            await session.on_connected()
            return
        await session.handle.initialize_flow()
        if on_connected is not None:
            await on_connected(driven)

    hooks = replace(session.hooks(), on_connected=connected)
    session.handle = build_call(compiled, media, providers or FakeProviders(script), session.record, hooks, session)
    session.handle.gate.armed = opener
    driven = Driven(session.handle, media, session.record, script, session=session)
    with capture_logs() as logs:
        run = asyncio.create_task(session.live())
        try:
            async with asyncio.timeout(20):
                await asyncio.gather(asyncio.shield(run), caller(driven))
        finally:
            if not run.done():
                await session.handle.hard_cancel()
                await run
            for task in list(session.tasks):
                task.cancel()
    driven.logs, driven.ends = logs, [session.reason] if session.reason else []
    return driven


def events(driven: Driven, kind: str) -> list[dict[str, Any]]:
    return [event.payload for event in driven.record.events if event.type == kind]


def spoken(driven: Driven) -> list[str]:
    return [turn.spoken_text for turn in driven.record.turns if turn.role == "assistant"]


def logged(driven: Driven, event: str) -> list[Any]:
    return [log for log in driven.logs if log["event"] == event]


async def until_closed(driven: Driven) -> None:
    while not driven.media.closed.is_set():
        await driven.media.send_silence(0.2)


async def until(driven: Driven, done: Callable[[], bool]) -> None:
    async with asyncio.timeout(15):
        while not done():
            await driven.media.send_silence(0.2)


def with_limits(compiled: CompiledCall, wrap_up_before_end_s: int | None = None, **limits: int) -> CompiledCall:
    policies = compiled.policies
    update: dict[str, Any] = {
        "policies": policies.model_copy(update={"limits": policies.limits.model_copy(update=limits)})
    }
    if wrap_up_before_end_s is not None:
        turn = compiled.turn_profile
        config = turn.config.model_copy(
            update={
                "max_duration": turn.config.max_duration.model_copy(
                    update={"wrap_up_before_end_s": wrap_up_before_end_s}
                )
            }
        )
        update["turn_profile"] = turn.model_copy(update={"config": config})
    return compiled.model_copy(update=update)
