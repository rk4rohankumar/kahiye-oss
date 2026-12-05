import asyncio
import base64
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest
from factories import ensure_bucket, minio_env, minio_fields, worker_app
from sqlalchemy import Row, select
from typer.testing import CliRunner, Result

from kahiye.audio import FakeSpeech, PrerenderError, PrerenderReport, SpeechError, prerender_tenant
from kahiye.callsetup import prepare_call
from kahiye.cli import app
from kahiye.compiler import PRERENDER_KINDS, TextInputs, fixed_text_cache_key, load_platform_texts, render_fixed_texts
from kahiye.contracts import CallSetupInputs, FixedTextKey, Locale, TurnProfileRef, Voice
from kahiye.core.db import tenant_tx
from kahiye.core.models.config import AudioCacheEntry
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage, audio_cache_key
from kahiye.jobs.audio import defer_prerender
from kahiye.jobs.deps import open_job_deps
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings
from kahiye.tenants.starter import starter_agent, starter_persona

runner = CliRunner()
KEY = base64.b64encode(bytes(range(32))).decode()
VOICE = Voice(speaker="shreya", pace=1.0)
KINDS = [
    "apology",
    "closing",
    "disclosure",
    "escalation_alerted",
    "escalation_handoff",
    "greeting",
    "recording_stopped",
    "tool_filler",
    "ttft_filler",
]


class FailingSpeech(FakeSpeech):
    def __init__(self, fail_on: str):
        self.fail_on = fail_on

    async def synthesise(self, text: str, locale: Locale, voice: Voice) -> bytes:
        if text == self.fail_on:
            raise SpeechError("Sarvam TTS returned 500: overloaded")
        return await super().synthesise(text, locale, voice)


@pytest.fixture
def settings(pg, minio) -> Settings:
    fields = {"env": "test", "provider_mode": "fake", "database_url": pg.app_rw_dsn, "dev_kms_key": KEY}
    return Settings.model_validate(fields | minio_fields(minio))


@pytest.fixture
def storage(settings) -> Storage:
    return ensure_bucket(settings, "audio_cache")


async def demo(engine) -> TenantIds:
    return await create_tenant(
        engine,
        slug="demo",
        legal_name="Demo",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=True,
        tenant_settings=TenantSettings(),
    )


def starter_texts(ids: TenantIds) -> dict[FixedTextKey, str]:
    ref = TurnProfileRef(name="pstn_c", version=1)
    inputs = TextInputs(
        agent=starter_agent(persona_id=ids.persona_id, locale="hi-IN", turn_profile=ref),
        agent_name="Starter agent",
        persona=starter_persona("hi-IN"),
        brand={},
        legal_name="Demo",
        constants={},
        recording=True,
        human_offer=False,
    )
    return render_fixed_texts(inputs, load_platform_texts(), "hi-IN")


async def entries(engine, tenant_id: UUID) -> dict[str, Row[Any]]:
    async with tenant_tx(engine, tenant_id) as conn:
        rows = (await conn.execute(select(AudioCacheEntry))).all()
    return {row.kind: row for row in rows}


async def cli(*args: str, env: dict[str, str]) -> Result:
    return await asyncio.to_thread(runner.invoke, app, list(args), env=env)


async def test_prerender_writes_nine_objects_and_ready_rows(rw_engine, storage):
    ids = await demo(rw_engine)
    assert await prerender_tenant(rw_engine, storage, FakeSpeech(), ids.tenant_id) == PrerenderReport(9, 0)
    texts, rows = starter_texts(ids), await entries(rw_engine, ids.tenant_id)
    assert sorted(rows) == KINDS
    for key, kind in PRERENDER_KINDS.items():
        row, cache_key = rows[kind], fixed_text_cache_key(texts[key], "hi-IN", VOICE)
        assert (row.cache_key, row.locale, row.format, row.status) == (cache_key, "hi-IN", "ulaw8k", "ready")
        assert row.object_key == audio_cache_key(ids.tenant_id, ids.persona_version_id, cache_key)
        assert storage.get("audio_cache", row.object_key) == await FakeSpeech().synthesise(texts[key], "hi-IN", VOICE)


async def test_prerender_is_idempotent(rw_engine, storage):
    ids = await demo(rw_engine)
    await prerender_tenant(rw_engine, storage, FakeSpeech(), ids.tenant_id)
    before = await entries(rw_engine, ids.tenant_id)
    assert await prerender_tenant(rw_engine, storage, FakeSpeech(), ids.tenant_id) == PrerenderReport(0, 9)
    after = await entries(rw_engine, ids.tenant_id)
    assert {kind: (row.id, row.updated_at) for kind, row in after.items()} == {
        kind: (row.id, row.updated_at) for kind, row in before.items()
    }


async def test_prerender_keys_match_what_compile_looks_up(rw_engine, storage):
    ids = await demo(rw_engine)
    await prerender_tenant(rw_engine, storage, FakeSpeech(), ids.tenant_id)
    rows = await entries(rw_engine, ids.tenant_id)
    inputs = CallSetupInputs(
        tenant_id=ids.tenant_id,
        direction="web",
        call_id=UUID("0199a6f0-0000-7000-8000-000000000020"),
        now=datetime(2026, 9, 28, 10, 0, tzinfo=UTC),
        lookup_budget_ms=1500,
        retries=0,
    )
    texts = (await prepare_call(rw_engine, inputs, env="test", dry_run=False)).compiled.fixed_texts["hi-IN"]
    for key in ("disclosure", "greeting", "apology", "closing", "ttft_filler"):
        assert texts[key].audio_key == rows[PRERENDER_KINDS[key]].object_key, key
        assert storage.get("audio_cache", texts[key].audio_key), key


async def test_prerender_failure_marks_the_row_failed_and_raises(rw_engine, storage):
    ids = await demo(rw_engine)
    speech = FailingSpeech(starter_texts(ids)["apology"])
    with pytest.raises(PrerenderError) as caught:
        await prerender_tenant(rw_engine, storage, speech, ids.tenant_id)
    assert str(caught.value) == "apology hi-IN: Sarvam TTS returned 500: overloaded"
    rows = await entries(rw_engine, ids.tenant_id)
    assert {kind: row.status for kind, row in rows.items()} == {
        "disclosure": "ready",
        "greeting": "ready",
        "apology": "failed",
    }
    assert await prerender_tenant(rw_engine, storage, FakeSpeech(), ids.tenant_id) == PrerenderReport(7, 2)
    rows = await entries(rw_engine, ids.tenant_id)
    assert sorted(rows) == KINDS and {row.status for row in rows.values()} == {"ready"}


async def test_prerender_storage_failure_marks_the_row_failed(rw_engine, settings):
    ids = await demo(rw_engine)
    missing = Storage(settings.model_copy(update={"bucket_audio_cache": "kahiye-test-missing"}))
    with pytest.raises(PrerenderError, match=r"^disclosure hi-IN: put kahiye-test-missing/.*NoSuchBucket"):
        await prerender_tenant(rw_engine, missing, FakeSpeech(), ids.tenant_id)
    assert {kind: row.status for kind, row in (await entries(rw_engine, ids.tenant_id)).items()} == {
        "disclosure": "failed"
    }


async def test_prerender_job_runs_through_the_worker(pg, settings, storage, rw_engine):
    ids = await demo(rw_engine)
    jobs = worker_app(pg.app_rw_dsn)
    async with jobs.open_async(), open_job_deps(settings, jobs) as deps:
        await defer_prerender(jobs, ids.tenant_id)
        await defer_prerender(jobs, ids.tenant_id)
        await jobs.run_worker_async(
            queues=["audio"], wait=False, install_signal_handlers=False, additional_context={"deps": deps}
        )
    with psycopg.connect(pg.superuser_dsn) as conn:
        done = conn.execute("select task_name, queue_name, queueing_lock, args, status from procrastinate_jobs")
        assert done.fetchall() == [
            (
                "audio.prerender",
                "audio",
                f"audio.prerender:{ids.tenant_id}",
                {"tenant_id": str(ids.tenant_id)},
                "succeeded",
            )
        ]
    assert {row.status for row in (await entries(rw_engine, ids.tenant_id)).values()} == {"ready"}


async def test_audio_prerender_cli_reports_counts(cli_env, rw_engine, storage, minio):
    await demo(rw_engine)
    env = {"KAHIYE_ENV": "test", "KAHIYE_PROVIDER_MODE": "fake"} | minio_env(minio)
    first = await cli("audio", "prerender", "--tenant", "demo", env=env)
    assert (first.exit_code, first.stdout, first.stderr) == (0, "rendered 9, skipped 0\n", "")
    second = await cli("audio", "prerender", "--tenant", "demo", env=env)
    assert (second.exit_code, second.stdout) == (0, "rendered 0, skipped 9\n")


async def test_audio_prerender_cli_unknown_tenant_exits_1(cli_env, minio):
    env = {"KAHIYE_ENV": "test", "KAHIYE_PROVIDER_MODE": "fake"} | minio_env(minio)
    result = await cli("audio", "prerender", "--tenant", "nobody", env=env)
    assert (result.exit_code, result.stderr) == (1, "no tenant with slug nobody\n")


async def test_audio_prerender_cli_needs_the_sarvam_key_in_live_mode(cli_env, rw_engine, minio):
    ids = await demo(rw_engine)
    result = await cli("audio", "prerender", "--tenant", "demo", env={"KAHIYE_ENV": "test"} | minio_env(minio))
    assert (result.exit_code, result.stderr) == (1, "missing settings: KAHIYE_SARVAM_API_KEY\n")
    assert await entries(rw_engine, ids.tenant_id) == {}


async def test_audio_prerender_cli_closed_port_prints_one_line(minio):
    env = {
        "KAHIYE_ENV": "test",
        "KAHIYE_PROVIDER_MODE": "fake",
        "KAHIYE_DATABASE_URL": "postgresql://app_rw:unused@127.0.0.1:9/kahiye",
    } | minio_env(minio)
    result = await cli("audio", "prerender", "--tenant", "demo", env=env)
    assert result.exit_code == 1
    assert result.stderr.startswith('connection failed: connection to server at "127.0.0.1", port 9 failed')
    assert "Traceback" not in result.stderr and "unused" not in result.stderr


async def test_audio_prerender_agent_option(cli_env, rw_engine, storage, minio):
    ids = await demo(rw_engine)
    env = {"KAHIYE_ENV": "test", "KAHIYE_PROVIDER_MODE": "fake"} | minio_env(minio)
    unknown = await cli("audio", "prerender", "--tenant", "demo", "--agent", "nobody", env=env)
    assert (unknown.exit_code, unknown.stderr) == (1, "no agent with slug nobody\n")
    starter = await cli("audio", "prerender", "--tenant", "demo", "--agent", "starter", env=env)
    assert (starter.exit_code, starter.stdout) == (0, "rendered 9, skipped 0\n")
    assert sorted(await entries(rw_engine, ids.tenant_id)) == KINDS
    no_storage = await cli(
        "audio", "prerender", "--tenant", "demo", env={"KAHIYE_ENV": "test", "KAHIYE_PROVIDER_MODE": "fake"}
    )
    assert (no_storage.exit_code, no_storage.stderr) == (
        1,
        "missing settings: KAHIYE_S3_ENDPOINT_URL, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY\n",
    )
    closed = await cli(
        "audio",
        "prerender",
        "--tenant",
        "demo",
        "--agent",
        "starter",
        env={"KAHIYE_DATABASE_URL": "postgresql://app_rw:unused@127.0.0.1:9/kahiye"}
        | {"KAHIYE_ENV": "test", "KAHIYE_PROVIDER_MODE": "fake"}
        | minio_env(minio),
    )
    assert closed.exit_code == 1
    assert closed.stderr.startswith('connection failed: connection to server at "127.0.0.1", port 9 failed')
