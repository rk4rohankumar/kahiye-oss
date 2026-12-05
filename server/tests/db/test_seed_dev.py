import asyncio
import base64
import io
import json
import re
import wave

import click
import httpx
import psycopg
import pytest
import respx
from factories import ensure_bucket, insert_phone_number, insert_row, insert_tenant, minio_env, minio_fields
from psycopg.types.json import Jsonb
from pydantic import SecretStr
from sqlalchemy import func, select
from typer.testing import CliRunner, Result

from kahiye.audio import FakeSpeech
from kahiye.cli import app
from kahiye.contracts import AgentConfig, PersonaConfig, config_hash
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import kms_from_settings, secret_context
from kahiye.core.models.config import Agent, AgentVersion, AudioCacheEntry, Persona, PersonaVersion
from kahiye.core.models.integrations import Integration
from kahiye.core.models.telephony import A2pDeclaration, CallingPolicy, CarrierAccount, PhoneNumber
from kahiye.core.models.tenancy import ApiKey, Secret, Tenant
from kahiye.core.platform_settings import allowlist_add
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage, fallback_xml_key
from kahiye.tenants.api_keys import SCOPES
from kahiye.tenants.seed_dev import SeedRefused, seed_dev
from kahiye.tenants.service import find_tenant_id

runner = CliRunner()
KEY = base64.b64encode(bytes(range(32))).decode()
AUTH_ID = "MAXXXXXXXXXXXXXXXXXX"
APP_ID = "11111111111111111"
NUMBER = "+919000000001"
FALLBACK = "+919000000002"
WEBHOOK = "https://hooks.example.test/kahiye"
ACCOUNT = f"/v1/Account/{AUTH_ID}"
TOKEN = re.compile(r"kh_test_[0-9a-f]{12}_[A-Za-z0-9_-]{43}")
FALLBACK_REQUIRED = "--fallback-e164 is required when the demo tenant does not exist"
STALE = (
    "the demo agent or persona no longer validates as AgentConfig/PersonaConfig v1;"
    " reset the dev database: docker compose -f compose.dev.yml down -v && make db\n"
)
PRERENDER_SKIPPED = (
    "warning: audio prerender skipped: set KAHIYE_SARVAM_API_KEY in server/.env,"
    " then run kahiye audio prerender --tenant demo"
)
WINDOW = {"days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "start": "09:00", "end": "21:00"}
APPLICATION = {
    "answer_url": "https://voice.example.test/plivo/answer",
    "answer_method": "POST",
    "hangup_url": "https://voice.example.test/plivo/hangup",
    "hangup_method": "POST",
    "fallback_answer_url": "",
    "fallback_method": "GET",
}
SEED_ENV = {
    "KAHIYE_ENV": "dev",
    "KAHIYE_VOICE_BASE_URL": "https://voice.example.test",
    "KAHIYE_PLIVO_AUTH_ID": AUTH_ID,
    "KAHIYE_PLIVO_AUTH_TOKEN": "plivo-test-token",
    "KAHIYE_DEV_KMS_KEY": KEY,
}
SEEDED_TABLES = (
    Tenant,
    Persona,
    PersonaVersion,
    Agent,
    AgentVersion,
    Secret,
    CarrierAccount,
    CallingPolicy,
    A2pDeclaration,
    PhoneNumber,
    ApiKey,
)


@pytest.fixture
def dev_settings(pg, minio) -> Settings:
    settings = Settings.model_validate(
        {
            "env": "dev",
            "database_url": pg.app_rw_dsn,
            "voice_base_url": "https://voice.example.test",
            "plivo_auth_id": AUTH_ID,
            "plivo_auth_token": "plivo-test-token",
            "dev_kms_key": KEY,
        }
        | minio_fields(minio)
    )
    ensure_bucket(settings, "fallback")
    return settings


@pytest.fixture
async def allowlisted(rw_engine) -> None:
    await allowlist_add(rw_engine, "voice.example.test", "0001", updated_by="test")


def sarvam_wav() -> str:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(8000)
        writer.writeframes(b"\x10\x00" * 2400)
    return base64.b64encode(buffer.getvalue()).decode()


@pytest.fixture
def sarvam():
    with respx.mock(base_url="https://api.sarvam.ai", assert_all_called=False) as mock:
        yield mock.post("/text-to-speech").respond(200, json={"request_id": "r1", "audios": [sarvam_wav()]})


@pytest.fixture
def prerender_env(minio) -> dict[str, str]:
    for bucket in ("audio_cache", "fallback"):
        ensure_bucket(Settings.model_validate({"env": "dev"} | minio_fields(minio)), bucket)
    return SEED_ENV | {"KAHIYE_SARVAM_API_KEY": "sarvam-test-key"} | minio_env(minio)


@pytest.fixture
def plivo():
    with respx.mock(base_url="https://api.plivo.com", assert_all_called=False) as mock:
        mock.post(f"{ACCOUNT}/Application/", name="create").respond(201, json={"message": "created", "app_id": APP_ID})
        mock.post(f"{ACCOUNT}/Application/{APP_ID}/", name="update").respond(202, json={"message": "changed"})
        mock.post(f"{ACCOUNT}/Number/919000000001/", name="link").respond(202, json={"message": "changed"})
        yield mock


async def seed(
    settings, engine, *, fallback_e164: str | None = FALLBACK, a2p_dlt_ref=None, new_key=False, storage=True
):
    async with httpx.AsyncClient() as http:
        return await seed_dev(
            settings,
            engine,
            kms_from_settings(settings),
            http,
            number=NUMBER,
            fallback_e164=fallback_e164,
            a2p_dlt_ref=a2p_dlt_ref,
            new_key=new_key,
            storage=Storage(settings) if storage else None,
            speech=FakeSpeech() if storage else None,
        )


async def cli(*args: str, env: dict[str, str] = SEED_ENV) -> Result:
    return await asyncio.to_thread(runner.invoke, app, list(args), env=env)


async def rows(engine, tenant_id, model) -> list:
    async with tenant_tx(engine, tenant_id) as conn:
        return list((await conn.execute(select(model))).all())


async def counts(engine, tenant_id) -> list[int]:
    async with tenant_tx(engine, tenant_id) as conn:
        return [await conn.scalar(select(func.count()).select_from(model)) or 0 for model in SEEDED_TABLES]


def calls(plivo) -> tuple[int, int, int]:
    return plivo["create"].call_count, plivo["update"].call_count, plivo["link"].call_count


async def test_seed_dev_refuses_outside_dev(dev_settings, rw_engine, allowlisted, plivo):
    with pytest.raises(SeedRefused, match="seed-dev runs only when KAHIYE_ENV=dev, not test"):
        await seed(dev_settings.model_copy(update={"env": "test"}), rw_engine)
    assert await find_tenant_id(rw_engine, "demo") is None
    assert calls(plivo) == (0, 0, 0)


async def test_seed_dev_refuses_until_the_voice_host_is_allowlisted(dev_settings, rw_engine, plivo):
    with pytest.raises(SeedRefused, match=re.escape("kahiye platform-settings allowlist add voice.example.test --adr")):
        await seed(dev_settings, rw_engine)
    assert await find_tenant_id(rw_engine, "demo") is None
    assert calls(plivo) == (0, 0, 0)


async def test_seed_dev_refuses_a_number_live_in_another_tenant(dev_settings, rw_engine, allowlisted, plivo):
    other = await insert_tenant(rw_engine, slug="acme")
    await insert_phone_number(rw_engine, other.tenant_id, e164=NUMBER)
    with pytest.raises(SeedRefused, match=re.escape("+919000000001 is registered to another tenant")):
        await seed(dev_settings, rw_engine)
    assert await find_tenant_id(rw_engine, "demo") is None
    assert calls(plivo) == (0, 0, 0)


async def test_seed_dev_first_run_creates_everything(dev_settings, rw_engine, allowlisted, plivo):
    result = await seed(dev_settings, rw_engine)
    tenant_id = result.tenant_id
    assert (result.created, result.plivo_app_id) == (True, APP_ID)
    assert await find_tenant_id(rw_engine, "demo") == tenant_id

    [tenant] = await rows(rw_engine, tenant_id, Tenant)
    assert (tenant.slug, tenant.legal_name, tenant.sector, tenant.timezone, tenant.internal) == (
        "demo",
        "Demo",
        "other",
        "Asia/Kolkata",
        True,
    )
    assert (tenant.settings["personal_data_enabled"], tenant.settings["fallback_e164"]) == (True, FALLBACK)
    assert (tenant.settings["fallback_locale"], tenant.fallback_xml_hash.startswith("sha256:")) == ("hi-IN", True)
    [agent_version] = await rows(rw_engine, tenant_id, AgentVersion)
    [persona_version] = await rows(rw_engine, tenant_id, PersonaVersion)
    assert agent_version.config_hash == config_hash(AgentConfig.model_validate(agent_version.config))
    assert persona_version.config_hash == config_hash(PersonaConfig.model_validate(persona_version.config))

    [secret] = await rows(rw_engine, tenant_id, Secret)
    assert (secret.name, secret.purpose, secret.kms_key_id) == ("plivo-auth-token", "carrier", "local")
    plaintext = kms_from_settings(dev_settings).decrypt(secret.ciphertext, secret_context(tenant_id, secret.id))
    assert plaintext == b"plivo-test-token"
    [carrier] = await rows(rw_engine, tenant_id, CarrierAccount)
    assert (carrier.provider, carrier.auth_id, carrier.token_secret_id, carrier.api_base, carrier.pacing_key) == (
        "plivo",
        AUTH_ID,
        secret.id,
        "https://api.plivo.com",
        AUTH_ID,
    )
    assert carrier.plivo_app_id == APP_ID
    [policy] = await rows(rw_engine, tenant_id, CallingPolicy)
    assert (policy.purpose, policy.windows, policy.caps) == ("service", [WINDOW], {})
    [a2p] = await rows(rw_engine, tenant_id, A2pDeclaration)
    assert (a2p.cli_ranges, a2p.purposes, a2p.status, a2p.dlt_ref, a2p.declared_at) == (
        [NUMBER],
        ["service"],
        "draft",
        None,
        None,
    )
    assert [w for w in result.warnings if "a2p_enforce_from (2026-11-17)" in w] == result.warnings != []
    [number] = await rows(rw_engine, tenant_id, PhoneNumber)
    assert (number.e164, number.alias, number.series, number.purposes, number.inbound_enabled) == (
        NUMBER,
        "kahiye-dev-1",
        "landline_10d",
        ["service"],
        True,
    )
    assert (number.a2p_declaration_id, number.carrier_account_id, number.inbound_reserve_slots) == (
        a2p.id,
        carrier.id,
        2,
    )

    assert calls(plivo) == (1, 0, 1)
    assert json.loads(plivo["create"].calls.last.request.content) == APPLICATION | {"app_name": "kahiye-dev-demo"}
    assert json.loads(plivo["link"].calls.last.request.content) == {"app_id": APP_ID}
    [key] = await rows(rw_engine, tenant_id, ApiKey)
    assert result.api_key is not None and TOKEN.fullmatch(result.api_key.token)
    assert (key.id, key.name, key.scopes, key.revoked_at) == (result.api_key.key_id, "seed-dev", list(SCOPES), None)


async def test_seed_dev_rerun_updates_in_place_and_repushes_urls(dev_settings, rw_engine, allowlisted, plivo):
    first = await seed(dev_settings, rw_engine)
    before = await counts(rw_engine, first.tenant_id)
    [secret_before] = await rows(rw_engine, first.tenant_id, Secret)

    second = await seed(dev_settings, rw_engine, fallback_e164="+919000000003")
    assert (second.tenant_id, second.created, second.plivo_app_id, second.api_key) == (
        first.tenant_id,
        False,
        APP_ID,
        None,
    )
    assert await counts(rw_engine, first.tenant_id) == before == [1] * len(SEEDED_TABLES)
    assert calls(plivo) == (1, 1, 2)
    assert json.loads(plivo["update"].calls.last.request.content) == APPLICATION
    [tenant] = await rows(rw_engine, first.tenant_id, Tenant)
    assert tenant.settings["fallback_e164"] == "+919000000003"
    [secret] = await rows(rw_engine, first.tenant_id, Secret)
    assert secret.id == secret_before.id
    assert kms_from_settings(dev_settings).decrypt(secret.ciphertext, secret_context(first.tenant_id, secret.id)) == (
        b"plivo-test-token"
    )

    third = await seed(dev_settings, rw_engine, fallback_e164=None)
    assert (third.created, third.api_key) == (False, None)
    [tenant] = await rows(rw_engine, first.tenant_id, Tenant)
    assert tenant.settings["fallback_e164"] == "+919000000003"

    rotated = await seed(
        dev_settings.model_copy(update={"plivo_auth_token": SecretStr("plivo-rotated-token")}),
        rw_engine,
        fallback_e164=None,
    )
    [secret] = await rows(rw_engine, first.tenant_id, Secret)
    assert (rotated.created, secret.id) == (False, secret_before.id)
    assert kms_from_settings(dev_settings).decrypt(secret.ciphertext, secret_context(first.tenant_id, secret.id)) == (
        b"plivo-rotated-token"
    )


async def test_seed_dev_new_key_creates_a_second_key(dev_settings, rw_engine, allowlisted, plivo):
    first = await seed(dev_settings, rw_engine)
    second = await seed(dev_settings, rw_engine, new_key=True)
    assert first.api_key is not None and second.api_key is not None
    assert second.api_key.prefix != first.api_key.prefix
    keys = await rows(rw_engine, first.tenant_id, ApiKey)
    assert sorted(k.prefix for k in keys) == sorted([first.api_key.prefix, second.api_key.prefix])
    assert all(k.revoked_at is None and k.scopes == list(SCOPES) for k in keys)


async def test_seed_dev_with_a2p_dlt_ref_records_the_declaration(dev_settings, rw_engine, allowlisted, plivo):
    result = await seed(dev_settings, rw_engine, a2p_dlt_ref="DLT-TEST-1")
    assert result.warnings == []
    [a2p] = await rows(rw_engine, result.tenant_id, A2pDeclaration)
    assert (a2p.status, a2p.dlt_ref, a2p.cli_ranges) == ("recorded", "DLT-TEST-1", [NUMBER])
    assert a2p.declared_at is not None

    rerun = await seed(dev_settings, rw_engine)
    assert rerun.warnings == []
    [kept] = await rows(rw_engine, result.tenant_id, A2pDeclaration)
    assert (kept.id, kept.status, kept.dlt_ref, kept.declared_at) == (a2p.id, "recorded", "DLT-TEST-1", a2p.declared_at)


async def test_seed_dev_requires_fallback_on_first_run(cli_env, rw_engine, allowlisted, plivo):
    for args, message in (
        (["--number", NUMBER], FALLBACK_REQUIRED),
        (["--number", NUMBER, "--fallback-e164", ""], FALLBACK_REQUIRED),
        (["--number", "", "--fallback-e164", FALLBACK], "--number must be an E.164 number"),
        (["--number", "9000000001", "--fallback-e164", FALLBACK], "--number must be an E.164 number"),
        (["--number", NUMBER, "--fallback-e164", "9000000002"], "--fallback-e164 must be an E.164 number"),
        (["--fallback-e164", FALLBACK], "Missing option '--number'"),
    ):
        result = await cli("seed-dev", *args)
        assert result.exit_code == 2, args
        assert message in click.unstyle(result.stderr)
    assert await find_tenant_id(rw_engine, "demo") is None
    assert calls(plivo) == (0, 0, 0)


async def test_seed_dev_cli_exits_1_when_refused_or_plivo_fails(cli_env, rw_engine, plivo):
    missing = await cli("seed-dev", "--number", NUMBER, env={"KAHIYE_ENV": "dev"})
    assert missing.exit_code == 1
    assert missing.stderr == (
        "missing settings: KAHIYE_PLIVO_AUTH_ID, KAHIYE_PLIVO_AUTH_TOKEN, KAHIYE_VOICE_BASE_URL, KAHIYE_DEV_KMS_KEY\n"
    )
    refused = await cli("seed-dev", "--number", NUMBER, "--fallback-e164", FALLBACK)
    assert refused.exit_code == 1
    assert "kahiye platform-settings allowlist add voice.example.test --adr <n>" in refused.stderr
    await allowlist_add(rw_engine, "voice.example.test", "0001", updated_by="test")
    plivo["create"].respond(401, json={"error": "authentication failed"})
    failed = await cli("seed-dev", "--number", NUMBER, "--fallback-e164", FALLBACK)
    assert failed.exit_code == 1
    assert "Plivo API returned 401" in failed.stderr
    plivo["create"].respond(201, json={"message": "created", "app_id": APP_ID})
    plivo["link"].respond(404, json={"error": "not found"})
    unlinked = await cli("seed-dev", "--number", NUMBER)
    assert unlinked.exit_code == 1
    assert "Plivo API returned 404" in unlinked.stderr
    tenant_id = await find_tenant_id(rw_engine, "demo")
    [carrier] = await rows(rw_engine, tenant_id, CarrierAccount)
    assert carrier.plivo_app_id == APP_ID
    plivo["link"].respond(202, json={"message": "changed"})
    retried = await cli("seed-dev", "--number", NUMBER)
    assert retried.exit_code == 0, retried.output
    assert calls(plivo) == (2, 1, 2)


async def test_seed_dev_cli_prints_the_token_once(cli_env, rw_engine, allowlisted, plivo):
    first = await cli("seed-dev", "--number", NUMBER, "--fallback-e164", FALLBACK)
    assert first.exit_code == 0, first.output
    tenant_id = await find_tenant_id(rw_engine, "demo")
    [token] = TOKEN.findall(first.stdout)
    assert first.stdout == (
        f"tenant {tenant_id} (created)\nnumber {NUMBER}\nplivo app {APP_ID}\napi key (shown once): {token}\n"
    )
    assert "warning: the a2p declaration for +919000000001 is draft" in first.stderr
    second = await cli("seed-dev", "--number", NUMBER)
    assert second.exit_code == 0, second.output
    assert second.stdout == f"tenant {tenant_id} (updated)\nnumber {NUMBER}\nplivo app {APP_ID}\n"


async def test_seed_dev_refuses_a_stale_agent_config(pg, cli_env, rw_engine, allowlisted, plivo):
    first = await cli("seed-dev", "--number", NUMBER, "--fallback-e164", FALLBACK)
    assert first.exit_code == 0, first.output
    tenant_id = await find_tenant_id(rw_engine, "demo")
    version_id = new_id()
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        [(agent_id,)] = su.execute("select default_agent_id from app.tenants where id = %s", (tenant_id,)).fetchall()
        insert_row(
            su,
            "agent_versions",
            id=version_id,
            tenant_id=tenant_id,
            agent_id=agent_id,
            version_no=2,
            config=Jsonb({"schema_version": 1}),
            config_hash="sha256:" + "0" * 64,
        )
        su.execute("update app.agents set current_version_id = %s where id = %s", (version_id, agent_id))
    stale = await cli("seed-dev", "--number", NUMBER)
    assert stale.exit_code == 1
    assert stale.stderr == STALE
    assert calls(plivo) == (1, 0, 1)


async def test_seed_dev_cli_prerenders_when_the_sarvam_key_is_set(
    cli_env, rw_engine, allowlisted, plivo, sarvam, prerender_env
):
    first = await cli("seed-dev", "--number", NUMBER, "--fallback-e164", FALLBACK, env=prerender_env)
    assert first.exit_code == 0, first.output
    assert first.stdout.endswith("audio prerender: rendered 9, skipped 0\n")
    assert (sarvam.call_count, PRERENDER_SKIPPED in first.stderr, "fallback" in first.stderr) == (11, False, False)
    second = await cli("seed-dev", "--number", NUMBER, env=prerender_env)
    assert second.exit_code == 0, second.output
    assert second.stdout.endswith("audio prerender: rendered 0, skipped 9\n")
    assert sarvam.call_count == 11
    tenant_id = await find_tenant_id(rw_engine, "demo")
    assert {row.status for row in await rows(rw_engine, tenant_id, AudioCacheEntry)} == {"ready"}


async def test_seed_dev_cli_skips_the_prerender_with_a_warning_without_a_key(cli_env, rw_engine, allowlisted, plivo):
    result = await cli("seed-dev", "--number", NUMBER, "--fallback-e164", FALLBACK)
    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines()[-1] == PRERENDER_SKIPPED
    assert "audio prerender:" not in result.stdout
    assert await rows(rw_engine, await find_tenant_id(rw_engine, "demo"), AudioCacheEntry) == []


async def test_seed_dev_cli_reports_a_failed_prerender_on_one_line(
    cli_env, rw_engine, allowlisted, plivo, sarvam, prerender_env
):
    sarvam.respond(500, text="overloaded")
    result = await cli("seed-dev", "--number", NUMBER, "--fallback-e164", FALLBACK, env=prerender_env)
    assert result.exit_code == 1
    assert result.stderr.splitlines()[-1] == "disclosure hi-IN: Sarvam TTS returned 500: overloaded"
    assert "Traceback" not in result.output
    tenant_id = await find_tenant_id(rw_engine, "demo")
    assert result.stdout.startswith(f"tenant {tenant_id} (created)\n")
    assert [row.status for row in await rows(rw_engine, tenant_id, AudioCacheEntry)] == ["failed"]


async def number_enabled(engine, tenant_id) -> bool:
    [number] = await rows(engine, tenant_id, PhoneNumber)
    return number.inbound_enabled


async def test_inbound_enable_requires_a_current_fallback_xml(pg, dev_settings, rw_engine, allowlisted, plivo):
    unpublished = await seed(dev_settings, rw_engine, storage=False)
    assert not await number_enabled(rw_engine, unpublished.tenant_id)
    assert unpublished.warnings[-2:] == [
        "fallback XML not published: set the storage settings and KAHIYE_SARVAM_API_KEY",
        "inbound calls to +919000000001 stay disabled until the fallback XML is published",
    ]
    published = await seed(dev_settings, rw_engine)
    assert await number_enabled(rw_engine, published.tenant_id)
    assert not [w for w in published.warnings if "fallback" in w]
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        su.execute("update app.tenants set fallback_xml_hash = %s", ("sha256:" + "0" * 64,))
    stale = await seed(dev_settings, rw_engine, storage=False)
    assert not await number_enabled(rw_engine, stale.tenant_id)
    assert stale.warnings[-1] == "inbound calls to +919000000001 stay disabled until the fallback XML is published"


async def test_changing_fallback_e164_republishes(dev_settings, rw_engine, allowlisted, plivo):
    first = await seed(dev_settings, rw_engine)
    storage = Storage(dev_settings)
    before = storage.get("fallback", fallback_xml_key(first.tenant_id)).decode()
    [tenant] = await rows(rw_engine, first.tenant_id, Tenant)
    await seed(dev_settings, rw_engine, fallback_e164="+919000000003")
    after = storage.get("fallback", fallback_xml_key(first.tenant_id)).decode()
    [changed] = await rows(rw_engine, first.tenant_id, Tenant)
    assert ("<Number>919000000002</Number>" in before, "<Number>919000000003</Number>" in after) == (True, True)
    assert changed.fallback_xml_hash != tenant.fallback_xml_hash
    assert await number_enabled(rw_engine, first.tenant_id)


async def test_seed_dev_webhook_url_inserts_integration_and_prints_the_secret_once(
    pg, cli_env, rw_engine, allowlisted, plivo
):
    first = await cli("seed-dev", "--number", NUMBER, "--fallback-e164", FALLBACK, "--webhook-url", WEBHOOK)
    assert first.exit_code == 0, first.output
    [secret] = re.findall(r"^webhook signing secret \(shown once\): (whsec_[A-Za-z0-9_-]{43})$", first.stdout, re.M)
    tenant_id = await find_tenant_id(rw_engine, "demo")
    assert tenant_id is not None
    [integration] = await rows(rw_engine, tenant_id, Integration)
    assert (integration.kind, integration.url, integration.events, integration.enabled) == (
        "webhook",
        WEBHOOK,
        ["call.escalated"],
        True,
    )
    [secret_row] = [s for s in await rows(rw_engine, tenant_id, Secret) if s.purpose == "webhook"]
    assert integration.signing_secret_ids == [secret_row.id]
    kms = kms_from_settings(Settings.model_validate({"env": "dev", "dev_kms_key": KEY}))
    assert kms.decrypt(secret_row.ciphertext, secret_context(tenant_id, secret_row.id)).decode() == secret
    moved = await cli("seed-dev", "--number", NUMBER, "--webhook-url", WEBHOOK + "/v2")
    assert moved.exit_code == 0 and "webhook signing secret" not in moved.stdout
    [integration] = await rows(rw_engine, tenant_id, Integration)
    assert integration.url == WEBHOOK + "/v2"
    rotated = await cli("seed-dev", "--number", NUMBER, "--new-webhook-secret")
    [new] = re.findall(r"^webhook signing secret \(shown once\): (whsec_\S+)$", rotated.stdout, re.M)
    [integration] = await rows(rw_engine, tenant_id, Integration)
    assert (new != secret, len(integration.signing_secret_ids), integration.signing_secret_ids[1]) == (
        True,
        2,
        secret_row.id,
    )
    bad = await cli("seed-dev", "--number", NUMBER, "--webhook-url", "http://hooks.example.test/kahiye")
    assert (bad.exit_code, "--webhook-url must be an https:// URL" in bad.stderr) == (2, True)
    assert secret not in first.stderr + moved.stdout + rotated.stderr


async def test_new_webhook_secret_needs_an_integration(cli_env, rw_engine, allowlisted, plivo):
    result = await cli("seed-dev", "--number", NUMBER, "--fallback-e164", FALLBACK, "--new-webhook-secret")
    assert (result.exit_code, result.stderr.splitlines()[-1]) == (
        2,
        "--new-webhook-secret needs a webhook integration: pass --webhook-url first",
    )
