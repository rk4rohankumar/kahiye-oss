import asyncio
import base64
import io
import wave

import psycopg
import pytest
from factories import ensure_bucket, insert_phone_number, minio_env, minio_fields
from psycopg.types.json import Jsonb
from typer.testing import CliRunner, Result

from kahiye.audio import FakeSpeech
from kahiye.audio.fallback import FallbackRefused, fallback_is_current, fallback_xml, publish_fallback_xml, xml_hash
from kahiye.cli import app
from kahiye.compiler import load_platform_texts
from kahiye.contracts import Voice
from kahiye.core.db import tenant_tx
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage, busy_wav_key, fallback_wav_key, fallback_xml_key
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings

runner = CliRunner()
KEY = base64.b64encode(bytes(range(32))).decode()
FALLBACK_BASE = "https://fallback.example.test"
VOICE_TEXTS = load_platform_texts().locales["hi-IN"]


@pytest.fixture
def settings(pg, minio) -> Settings:
    fields = {"env": "test", "provider_mode": "fake", "database_url": pg.app_rw_dsn, "dev_kms_key": KEY}
    return Settings.model_validate(fields | minio_fields(minio))


@pytest.fixture
def storage(settings) -> Storage:
    return ensure_bucket(settings, "fallback")


async def tenant(rw_engine, **settings) -> TenantIds:
    return await create_tenant(
        rw_engine,
        slug="demo",
        legal_name="Demo",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=True,
        tenant_settings=TenantSettings.model_validate(settings),
    )


def wav_frames(body: bytes) -> tuple[int, int, int, int]:
    with wave.open(io.BytesIO(body)) as reader:
        return reader.getnchannels(), reader.getsampwidth(), reader.getframerate(), reader.getnframes()


async def test_fallback_publish_uploads_xml_and_both_wavs(pg, rw_engine, settings, storage):
    ids = await tenant(rw_engine, fallback_e164="+919000000003", fallback_locale="hi-IN")
    await insert_phone_number(rw_engine, ids.tenant_id, e164="+919000000001")
    await insert_phone_number(rw_engine, ids.tenant_id, e164="+919000000009")
    deployed = settings.model_copy(update={"fallback_base_url": FALLBACK_BASE})
    digest = await publish_fallback_xml(rw_engine, storage, FakeSpeech(), deployed, ids.tenant_id)
    xml = storage.get("fallback", fallback_xml_key(ids.tenant_id)).decode()
    play = f"{FALLBACK_BASE}/{fallback_wav_key(ids.tenant_id, 'hi-IN')}"
    assert xml == fallback_xml(play_url=play, dial_e164="+919000000003", caller_id_e164="+919000000001")
    assert digest == xml_hash(xml)
    for key, text in ((busy_wav_key, VOICE_TEXTS.busy_line), (fallback_wav_key, VOICE_TEXTS.fallback_apology)):
        body = storage.get("fallback", key(ids.tenant_id, "hi-IN"))
        ulaw = await FakeSpeech().synthesise(text, "hi-IN", Voice(speaker="shreya", pace=1.0))
        assert wav_frames(body) == (1, 2, 8000, len(ulaw))
    with psycopg.connect(pg.superuser_dsn) as conn:
        [(stored,)] = conn.execute("select fallback_xml_hash from app.tenants where id = %s", (ids.tenant_id,))
    assert stored == digest
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        assert await fallback_is_current(conn, deployed, ids.tenant_id)
        assert not await fallback_is_current(conn, settings, ids.tenant_id)


async def test_fallback_publish_refuses_without_settings(pg, rw_engine, settings, storage):
    ids = await tenant(rw_engine, fallback_e164="+919000000003")
    with pytest.raises(FallbackRefused, match="^set fallback_e164 and fallback_locale"):
        await publish_fallback_xml(rw_engine, storage, FakeSpeech(), settings, ids.tenant_id)
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute("update app.tenants set settings = settings || %s", (Jsonb({"fallback_locale": "hi-IN"}),))
    with pytest.raises(FallbackRefused, match="^the tenant has no live number to use as the fallback caller ID$"):
        await publish_fallback_xml(rw_engine, storage, FakeSpeech(), settings, ids.tenant_id)
    await insert_phone_number(rw_engine, ids.tenant_id, e164="+919000000001")
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute("update app.tenants set settings = settings || %s", (Jsonb({"fallback_locale": "en-IN"}),))
    with pytest.raises(FallbackRefused, match="^the default persona has no voice for en-IN$"):
        await publish_fallback_xml(rw_engine, storage, FakeSpeech(), settings, ids.tenant_id)
    with psycopg.connect(pg.superuser_dsn) as conn:
        assert conn.execute("select fallback_xml_hash from app.tenants").fetchall() == [(None,)]


async def cli(*args: str, env: dict[str, str]) -> Result:
    return await asyncio.to_thread(runner.invoke, app, list(args), env=env)


async def test_fallback_publish_cli(cli_env, rw_engine, storage, minio):
    ids = await tenant(rw_engine, fallback_e164="+919000000003", fallback_locale="hi-IN")
    await insert_phone_number(rw_engine, ids.tenant_id, e164="+919000000001")
    env = {"KAHIYE_ENV": "test", "KAHIYE_PROVIDER_MODE": "fake"} | minio_env(minio)
    result = await cli("fallback", "publish", "--tenant", "demo", env=env)
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("fallback XML published: sha256:")
    unknown = await cli("fallback", "publish", "--tenant", "nobody", env=env)
    assert (unknown.exit_code, unknown.stderr) == (1, "no tenant with slug nobody\n")


async def test_fallback_publish_cli_closed_port(minio):
    env = {
        "KAHIYE_ENV": "test",
        "KAHIYE_PROVIDER_MODE": "fake",
        "KAHIYE_DATABASE_URL": "postgresql://app_rw:unused@127.0.0.1:9/kahiye",
    }
    missing = await cli("fallback", "publish", "--tenant", "demo", env=env)
    assert (missing.exit_code, missing.stderr) == (
        1,
        "missing settings: KAHIYE_S3_ENDPOINT_URL, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY\n",
    )
    result = await cli("fallback", "publish", "--tenant", "demo", env=env | minio_env(minio))
    assert result.exit_code == 1
    assert result.stderr.startswith('connection failed: connection to server at "127.0.0.1", port 9 failed')
    assert "Traceback" not in result.stderr and "unused" not in result.stderr
