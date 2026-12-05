import asyncio
import base64
import io
import struct
import wave
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import audioop
import psycopg
import pytest
import respx
from engine_harness import CALL_UUID, SeededTenant, engine_deps, engine_settings, fake_call, seed_inbound_tenant
from factories import PLIVO_AUTH_ID, ensure_bucket, heartbeat
from pipecat_strict import PIPECAT_STRICT
from procrastinate.exceptions import ConnectorException
from sqlalchemy import delete, select, update
from structlog.testing import capture_logs

import kahiye.engine.session as session
from kahiye.audio import FakeSpeech, SpeechError, prerender_tenant
from kahiye.compiler import fixed_text_cache_key
from kahiye.contracts import Locale, Voice
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.config import AudioCacheEntry
from kahiye.core.models.runtime import Call, CallEvent, CallTurn
from kahiye.core.models.tenancy import Tenant
from kahiye.core.storage import Storage, audio_cache_key, recording_key
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.engine.media import FakeMedia
from kahiye.engine.recording import upload_recording
from kahiye.engine.session import run_call
from kahiye.engine.socket import ClaimedCall
from kahiye.telephony.plivo.applications import PLIVO_API_BASE

pytestmark = PIPECAT_STRICT
KMS = LocalKms(bytes(range(32)))
RECORDINGS = "kahiye-test-call-recordings"
CLIPS = Path(__file__).parents[1] / "fixtures" / "audio"
TONE = audioop.lin2ulaw(struct.pack("<16h", *([64] * 8 + [-64] * 8)), 2)


class FailingSpeech(FakeSpeech):
    async def synthesise(self, text: str, locale: Locale, voice: Voice) -> bytes:
        raise SpeechError("Sarvam TTS returned 500: overloaded")


class RecordingClient:
    def __init__(self) -> None:
        self.puts: list[dict[str, Any]] = []

    def put_object(self, **params: Any) -> None:
        self.puts.append(params)


@pytest.fixture
async def deps(pg, minio):
    settings = engine_settings(pg, minio, bucket_recordings=RECORDINGS)
    for bucket in ("audio_cache", "recordings"):
        ensure_bucket(settings, bucket)
    async with engine_deps(settings) as deps:
        yield deps


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    await heartbeat(rw_engine, "local", cap=6)
    return await seed_inbound_tenant(rw_engine, KMS)


@pytest.fixture(autouse=True)
def plivo():
    with respx.mock(base_url=PLIVO_API_BASE, assert_all_called=False) as plivo:
        plivo.delete(f"/v1/Account/{PLIVO_AUTH_ID}/Call/{CALL_UUID}/").respond(204)
        yield plivo


async def prerendered(deps, tenant: SeededTenant) -> None:
    report = await prerender_tenant(deps.db, deps.storage, FakeSpeech(), tenant.tenant_id)
    assert report.rendered == 9


async def events(engine, tenant: SeededTenant) -> list[tuple[str, dict[str, Any]]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        rows = await conn.execute(select(CallEvent.type, CallEvent.payload).order_by(CallEvent.seq))
        return [(kind, payload) for kind, payload in rows]


async def turns(engine, tenant: SeededTenant) -> list[tuple[Any, ...]]:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        rows = await conn.execute(
            select(CallTurn.role, CallTurn.source, CallTurn.spoken_text, CallTurn.interrupted).order_by(CallTurn.seq)
        )
        return [tuple(row) for row in rows]


async def the_call(engine, tenant: SeededTenant) -> Any:
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        return (await conn.execute(select(Call))).one()


def jobs(pg) -> list[str]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return sorted(name for (name,) in conn.execute("select task_name from procrastinate_jobs").fetchall())


def played(media: FakeMedia) -> bytes:
    return b"".join(base64.b64decode(event["media"]["payload"]) for event in media.events("playAudio"))


def with_audio(call: ClaimedCall, **keys: str) -> ClaimedCall:
    texts = call.compiled.fixed_texts["hi-IN"]
    texts = {
        name: text.model_copy(update={"audio_key": keys.get(name, text.audio_key)}) for name, text in texts.items()
    }
    return replace(call, compiled=call.compiled.model_copy(update={"fixed_texts": {"hi-IN": texts}}))


async def cached_tone(deps, tenant: SeededTenant, name: str, seconds: float) -> str:
    key = audio_cache_key(tenant.tenant_id, tenant.persona_version_id, name)
    await asyncio.to_thread(deps.storage.put, "audio_cache", key, TONE * int(seconds * 500), content_type="audio/basic")
    return key


async def hang_up_after(media: FakeMedia, seconds: float) -> None:
    await media.send_silence(seconds)
    await media.disconnect()


def after_the_disclosure(call: ClaimedCall) -> float:
    return max(0.3, 0.06 * len(call.compiled.fixed_texts["hi-IN"]["disclosure"].text)) + 0.5


async def converse(deps, media: FakeMedia, call: ClaimedCall, caller) -> None:
    async with asyncio.timeout(30):
        await asyncio.gather(run_call(deps, media, call), caller())
    await asyncio.gather(*deps.background)


async def test_disclosure_plays_from_the_cache_entry(rw_engine, deps, tenant):
    await prerendered(deps, tenant)
    media, call = await fake_call(deps, FakeScript())
    disclosure = call.compiled.fixed_texts["hi-IN"]["disclosure"]
    assert disclosure.audio_key is not None
    await converse(deps, media, call, lambda: hang_up_after(media, after_the_disclosure(call)))
    rows = await events(rw_engine, tenant)
    assert [kind for kind, _ in rows] == ["node_enter", "disclosure_played", "call_ended"]
    assert rows[1][1] == {
        "template_version": call.compiled.compliance.disclosure_template_version,
        "locale": "hi-IN",
        "audio_key": disclosure.audio_key,
        "source": "cache",
    }
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        [first] = (await conn.execute(select(CallTurn.role, CallTurn.source, CallTurn.spoken_text).limit(1))).all()
    assert tuple(first) == ("assistant", "system", disclosure.text)


async def test_deleted_cache_entry_takes_the_live_tts_path(pg, rw_engine, deps, tenant):
    await prerendered(deps, tenant)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(delete(AudioCacheEntry).where(AudioCacheEntry.kind == "disclosure"))
    media, call = await fake_call(deps, FakeScript())
    disclosure = call.compiled.fixed_texts["hi-IN"]["disclosure"]
    assert disclosure.audio_key is None
    await converse(deps, media, call, lambda: hang_up_after(media, after_the_disclosure(call)))
    voice = call.compiled.providers.tts["hi-IN"]
    assert await events(rw_engine, tenant) == [
        ("node_enter", {"node": "main"}),
        (
            "disclosure_cache_miss",
            {"locale": "hi-IN", "cache_key": fixed_text_cache_key(disclosure.text, "hi-IN", voice)},
        ),
        (
            "disclosure_played",
            {
                "template_version": call.compiled.compliance.disclosure_template_version,
                "locale": "hi-IN",
                "audio_key": None,
                "source": "live_tts",
            },
        ),
        ("call_ended", {"ended_reason": "callee_hangup", "source": "engine"}),
    ]
    assert jobs(pg) == ["audio.prerender", "postcall"]


async def test_missing_cache_object_takes_the_live_tts_path(rw_engine, deps, tenant):
    await prerendered(deps, tenant)
    media, call = await fake_call(deps, FakeScript())
    key = call.compiled.fixed_texts["hi-IN"]["disclosure"].audio_key
    assert key is not None
    await asyncio.to_thread(deps.storage.delete, "audio_cache", key)
    await converse(deps, media, call, lambda: hang_up_after(media, 1.0))
    rows = dict(await events(rw_engine, tenant))
    assert "disclosure_cache_miss" in rows and rows["disclosure_played"]["source"] == "live_tts"


async def test_a_failed_prerender_defer_still_plays_the_disclosure_live(pg, monkeypatch, rw_engine, deps, tenant):
    async def defer_fails(*_: Any, **__: Any) -> None:
        raise ConnectorException("procrastinate down")

    monkeypatch.setattr(session, "defer_prerender", defer_fails)
    media, call = await fake_call(deps, FakeScript())
    with capture_logs() as logs:
        await converse(deps, media, call, lambda: hang_up_after(media, 1.0))
    rows = dict(await events(rw_engine, tenant))
    assert "disclosure_cache_miss" in rows and rows["disclosure_played"]["source"] == "live_tts"
    assert [log["error"] for log in logs if log["event"] == "prerender_defer_failed"] == [
        "ConnectorException('procrastinate down')"
    ]
    assert jobs(pg) == ["postcall"]


async def test_disclosure_synthesis_failure_ends_the_call(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript())
    await converse(replace(deps, speech=FailingSpeech()), media, call, lambda: hang_up_after(media, 3.0))
    row = await the_call(rw_engine, tenant)
    assert (row.ended_reason, row.recording_status, row.recording_key) == ("provider_error", "none", None)
    kinds = [kind for kind, _ in await events(rw_engine, tenant)]
    assert kinds == ["node_enter", "disclosure_cache_miss", "error", "recording_discarded", "call_ended"]


async def test_caller_talking_over_the_disclosure_is_transcribed_and_never_cuts_it(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript(transcripts=["ruko ruko ek minat"], replies=[FakeTurn("ji.")]))
    disclosure = await cached_tone(deps, tenant, "disclosure-test", 2.0)
    greeting = await cached_tone(deps, tenant, "greeting-test", 0.4)
    call = with_audio(call, disclosure=disclosure, greeting=greeting)

    async def caller() -> None:
        await media.send_silence(0.3)
        await media.send_audio((CLIPS / "ruko_ruko.ulaw").read_bytes())
        await hang_up_after(media, 2.0)

    await converse(deps, media, call, caller)
    assert TONE * 1000 in played(media)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        query = select(CallTurn.role, CallTurn.spoken_text, CallTurn.t_start_ms, CallTurn.t_end_ms)
        rows = (await conn.execute(query.order_by(CallTurn.t_start_ms))).all()
    [(_, _, start, end)] = [row for row in rows if row[1] == call.compiled.fixed_texts["hi-IN"]["disclosure"].text]
    [(_, _, said, _)] = [row for row in rows if row[0] == "user"]
    assert [row[1] for row in rows if row[0] == "user"] == ["ruko ruko ek minat"]
    assert start is not None and said is not None and end is not None and start <= said < end


async def test_greeting_is_interruptible(rw_engine, deps, tenant):
    media, call = await fake_call(deps, FakeScript(transcripts=["ruko ruko ek minat"], replies=[FakeTurn("ji.")]))
    disclosure = await cached_tone(deps, tenant, "disclosure-short", 0.2)
    greeting = await cached_tone(deps, tenant, "greeting-long", 3.0)
    call = with_audio(call, disclosure=disclosure, greeting=greeting)

    async def caller() -> None:
        await media.send_silence(0.3)
        await media.send_audio((CLIPS / "ruko_ruko.ulaw").read_bytes())
        await hang_up_after(media, 1.5)

    await converse(deps, media, call, caller)
    sent = played(media)
    assert TONE * 100 in sent and TONE * 1500 not in sent
    assert (await turns(rw_engine, tenant))[:2] == [
        ("assistant", "system", call.compiled.fixed_texts["hi-IN"]["disclosure"].text, False),
        ("assistant", "system", "", True),
    ]


async def test_recording_is_uploaded_with_its_tag_and_key(rw_engine, deps, tenant):
    await prerendered(deps, tenant)
    media, call = await fake_call(deps, FakeScript())
    deps.clock = lambda: datetime(2027, 5, 12, tzinfo=UTC)
    await converse(deps, media, call, lambda: hang_up_after(media, after_the_disclosure(call)))
    row = await the_call(rw_engine, tenant)
    key = recording_key(tenant.tenant_id, row.id, row.media_started_at.astimezone(UTC).date())
    assert (row.recording_status, row.recording_key) == ("uploaded", key)
    bucket = deps.settings.bucket_recordings
    tags = deps.storage.client.get_object_tagging(Bucket=bucket, Key=key)["TagSet"]
    assert tags == [{"Key": "kahiye-retention", "Value": "90d"}]
    with wave.open(io.BytesIO(deps.storage.get("recordings", key))) as reader:
        assert (reader.getnchannels(), reader.getsampwidth(), reader.getframerate()) == (2, 2, 8000)
        first = struct.unpack("<hh", reader.readframes(1))
        assert reader.getnframes() > 8000 and first[1] != 0


async def test_recording_off_leaves_status_none_and_no_object(rw_engine, deps, tenant):
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        settings = (await conn.execute(select(Tenant.settings))).scalar_one()
        await conn.execute(update(Tenant).values(settings=settings | {"recording_default": "off"}))
    media, call = await fake_call(deps, FakeScript())
    assert call.compiled.policies.recording is False
    await converse(deps, media, call, lambda: hang_up_after(media, 1.0))
    row = await the_call(rw_engine, tenant)
    assert (row.recording_status, row.recording_key) == ("none", None)
    listing = deps.storage.client.list_objects_v2(Bucket=deps.settings.bucket_recordings, Prefix=str(tenant.tenant_id))
    assert listing["KeyCount"] == 0


async def test_upload_failure_marks_the_recording_failed(rw_engine, deps, tenant):
    _, call = await fake_call(deps, FakeScript())
    missing = deps.settings.model_copy(update={"bucket_recordings": "kahiye-test-missing-bucket"})
    await upload_recording(
        replace(deps, storage=Storage(missing)),
        tenant_id=tenant.tenant_id,
        call_id=call.call_id,
        day=date(2026, 9, 29),
        stereo=struct.pack("<hh", 0, 5),
    )
    row = await the_call(rw_engine, tenant)
    assert row.recording_status == "failed"
    [(kind, payload)] = await events(rw_engine, tenant)
    assert (kind, payload["kind"]) == ("error", "recording_upload") and "NoSuchBucket" in payload["message"]


async def test_uploads_request_sse_kms_when_a_key_is_configured(rw_engine, deps, tenant):
    _, call = await fake_call(deps, FakeScript())
    client = RecordingClient()
    kms = deps.settings.model_copy(update={"s3_sse_kms_key_id": "alias/kahiye-test"})
    after_floor = replace(deps, storage=Storage(kms, client=client), clock=lambda: datetime(2027, 5, 13, tzinfo=UTC))
    day = date(2027, 5, 13)
    await upload_recording(
        after_floor, tenant_id=tenant.tenant_id, call_id=call.call_id, day=day, stereo=struct.pack("<hh", 0, 5)
    )
    [put] = client.puts
    assert (put["Key"], put["ContentType"], put["Tagging"]) == (
        recording_key(tenant.tenant_id, call.call_id, day),
        "audio/wav",
        "kahiye-retention=365d",
    )
    assert (put["ServerSideEncryption"], put["SSEKMSKeyId"], put["BucketKeyEnabled"]) == (
        "aws:kms",
        "alias/kahiye-test",
        True,
    )
    assert await events(rw_engine, tenant) == [("recording_retention_raised", {"requested": "90d", "applied": "365d"})]
    assert (await the_call(rw_engine, tenant)).recording_status == "uploaded"


async def test_a_crashed_upload_is_logged_and_forgotten(monkeypatch, deps, tenant):
    media, call = await fake_call(deps, FakeScript())

    async def crash(*args: Any, **kwargs: Any) -> None:
        raise OSError("connection refused")

    monkeypatch.setattr(session, "upload_recording", crash)
    with capture_logs() as logs:
        session.CallSession(deps, media, call).upload(struct.pack("<hh", 0, 5))
        await asyncio.wait(set(deps.background))

    assert deps.background == set()
    assert [(log["event"], log["error"]) for log in logs if log["log_level"] == "error"] == [
        ("recording_upload_crashed", "OSError('connection refused')")
    ]
