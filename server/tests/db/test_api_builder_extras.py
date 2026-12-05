import io
import wave
from collections.abc import AsyncIterator
from typing import Any

import httpx
import procrastinate
import pytest
from api_harness import ApiClient, api_client, make_api_deps, sign_in, unique
from factories import insert_tenant
from sqlalchemy import insert, text, update

from kahiye.audio.prerender import _clips  # noqa: PLC2701
from kahiye.audio.speech import SarvamSpeech
from kahiye.auth import throttle
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import AudioCacheEntry
from kahiye.jobs import app as jobs_app
from kahiye.tenants.api_keys import create_api_key
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings

VOICE = {"speaker": "shreya"}
SAMPLE = {"locale": "hi-IN", "voice": VOICE, "text": "नमस्ते"}


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


@pytest.fixture
async def client(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[ApiClient]:
    async with api_client(make_api_deps(pg, rw_engine, auth_engine, jobs)) as client:
        yield client


async def demo(rw_engine) -> TenantIds:
    return await create_tenant(
        rw_engine,
        slug=unique("t"),
        legal_name="Demo",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(),
    )


async def editor(client, auth_engine, rw_engine, tid):
    return await sign_in(client, auth_engine, rw_engine, email=f"{unique('ed')}@x.test", role="editor", tenant_id=tid)


async def set_entries(rw_engine, ids: TenantIds, statuses: list[str | None]) -> int:
    clips, _ = await _clips(rw_engine, ids.tenant_id, ids.agent_id)
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        for clip, status in zip(clips, statuses, strict=False):
            if status is None:
                continue
            await conn.execute(
                insert(AudioCacheEntry).values(
                    id=new_id(),
                    tenant_id=ids.tenant_id,
                    cache_key=clip.cache_key,
                    kind=clip.kind,
                    locale=clip.locale,
                    persona_version_id=clip.persona_version_id,
                    format="ulaw8k",
                    object_key=f"k/{clip.cache_key}",
                    status=status,
                )
            )
    return len(clips)


async def readiness(client, headers, agent_id) -> list[dict[str, Any]]:
    response = await client.get(f"/v1/agents/{agent_id}/audio", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def test_version_detail_returns_config_and_author_email(client, auth_engine, rw_engine):
    ids = await demo(rw_engine)
    user = await editor(client, auth_engine, rw_engine, ids.tenant_id)
    path = f"/v1/personas/{ids.persona_id}"
    draft = (await client.get(path, headers=user.headers(False))).json()
    published = await client.post(f"{path}/publish", headers=user.headers(True) | {"If-Match": str(draft["revision"])})
    assert published.status_code == 201, published.text
    version_id = published.json()["version_id"]
    detail = await client.get(f"{path}/versions/{version_id}", headers=user.headers(False))
    body = detail.json()
    assert detail.status_code == 200
    assert body["config"] == draft["draft_config"]
    assert body["published_by_email"].endswith("@x.test")
    listed = (await client.get(f"{path}/versions", headers=user.headers(False))).json()
    assert [(v["version_no"], v["published_by_email"]) for v in listed] == [(1, None), (2, body["published_by_email"])]
    missing = await client.get(f"{path}/versions/{new_id()}", headers=user.headers(False))
    assert (missing.status_code, missing.json()["code"]) == (404, "not_found")


async def test_version_detail_is_404_for_another_configs_or_tenants_version(client, auth_engine, rw_engine):
    ids, theirs = await demo(rw_engine), await demo(rw_engine)
    user = await editor(client, auth_engine, rw_engine, ids.tenant_id)
    headers = user.headers(False)
    own = await client.get(f"/v1/personas/{ids.persona_id}/versions/{ids.persona_version_id}", headers=headers)
    assert own.status_code == 200
    for path in (
        f"/v1/personas/{ids.persona_id}/versions/{ids.agent_version_id}",
        f"/v1/agents/{ids.agent_id}/versions/{ids.persona_version_id}",
        f"/v1/personas/{ids.persona_id}/versions/{theirs.persona_version_id}",
        f"/v1/personas/{theirs.persona_id}/versions/{theirs.persona_version_id}",
    ):
        response = await client.get(path, headers=headers)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path


async def test_audio_readiness_counts_ready_pending_and_missing(client, auth_engine, rw_engine):
    ids = await demo(rw_engine)
    headers = (await editor(client, auth_engine, rw_engine, ids.tenant_id)).headers(False)
    [before] = await readiness(client, headers, ids.agent_id)
    total = before["missing"]
    assert total > 0
    assert before | {"missing": 0} == {
        "persona_version_id": str(ids.persona_version_id),
        "persona_slug": before["persona_slug"],
        "locale": "hi-IN",
        "ready": 0,
        "pending": 0,
        "failed": 0,
        "missing": 0,
    }
    await set_entries(rw_engine, ids, ["ready", "ready", "pending", "failed"])
    [mixed] = await readiness(client, headers, ids.agent_id)
    assert (mixed["ready"], mixed["pending"], mixed["failed"], mixed["missing"]) == (2, 1, 1, total - 4)
    async with tenant_tx(rw_engine, ids.tenant_id) as conn:
        await conn.execute(update(AudioCacheEntry).values(status="ready"))
    await set_entries(rw_engine, ids, ["ready"] * total)
    [done] = await readiness(client, headers, ids.agent_id)
    assert (done["ready"], done["missing"]) == (total, 0)


async def test_voice_catalogue_contains_the_starter_voices(client, auth_engine, rw_engine):
    ids = await demo(rw_engine)
    user = await editor(client, auth_engine, rw_engine, ids.tenant_id)
    response = await client.get("/v1/voices", headers=user.headers(False))
    voices = {v["speaker"]: v for v in response.json()}
    assert response.status_code == 200
    assert (voices["shreya"]["gender"], voices["advait"]["gender"]) == ("female", "male")
    assert "hi-IN" in voices["shreya"]["locales"] and voices["shreya"]["label"]


async def test_sample_returns_8k_wav_with_the_fake_speech(client, auth_engine, rw_engine):
    ids = await demo(rw_engine)
    user = await editor(client, auth_engine, rw_engine, ids.tenant_id)
    response = await client.post("/v1/voices/sample", json=SAMPLE, headers=user.headers(True))
    assert (response.status_code, response.headers["content-type"]) == (200, "audio/wav")
    assert response.content[:4] == b"RIFF"
    with wave.open(io.BytesIO(response.content)) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (8000, 1, 2)
    viewer = await sign_in(
        client, auth_engine, rw_engine, email=f"{unique('v')}@x.test", role="viewer", tenant_id=ids.tenant_id
    )
    assert (await client.post("/v1/voices/sample", json=SAMPLE, headers=viewer.headers(True))).status_code == 403
    too_long = SAMPLE | {"text": "x" * 201}
    assert (await client.post("/v1/voices/sample", json=too_long, headers=user.headers(True))).status_code == 422


async def test_sample_refuses_a_speaker_outside_the_catalogue(client, auth_engine, rw_engine):
    ids = await demo(rw_engine)
    user = await editor(client, auth_engine, rw_engine, ids.tenant_id)
    unknown = await client.post(
        "/v1/voices/sample", json=SAMPLE | {"voice": {"speaker": "nobody"}}, headers=user.headers(True)
    )
    body = unknown.json()
    assert (unknown.status_code, body["code"], body["errors"][0]["loc"]) == (
        422,
        "validation_failed",
        ["body", "voice", "speaker"],
    )
    assert (await client.post("/v1/voices/sample", json=SAMPLE, headers=user.headers(True))).status_code == 200
    async with client.deps.auth_db.connect() as conn:
        keys = (await conn.execute(text("SELECT bucket_key FROM app.auth_throttle"))).scalars().all()
    assert keys == [throttle.voice_sample_user_key(user.user_id)]


async def test_31st_sample_in_an_hour_is_429(client, auth_engine, rw_engine):
    ids = await demo(rw_engine)
    user = await editor(client, auth_engine, rw_engine, ids.tenant_id)
    for _ in range(30):
        assert (await client.post("/v1/voices/sample", json=SAMPLE, headers=user.headers(True))).status_code == 200
    over = await client.post("/v1/voices/sample", json=SAMPLE, headers=user.headers(True))
    assert (over.status_code, over.json()["code"]) == (429, "rate_limited")
    assert int(over.headers["Retry-After"]) > 0
    other = await editor(client, auth_engine, rw_engine, ids.tenant_id)
    assert (await client.post("/v1/voices/sample", json=SAMPLE, headers=other.headers(True))).status_code == 200
    key = await create_api_key(rw_engine, ids.tenant_id, name="t", scopes=("config:write",), env="test")
    bearer = {"Authorization": f"Bearer {key.token}"}
    assert (await client.post("/v1/voices/sample", json=SAMPLE, headers=bearer)).status_code == 200


async def test_sample_without_sarvam_key_is_503(pg, rw_engine, auth_engine, jobs):
    http = httpx.AsyncClient()
    deps = make_api_deps(pg, rw_engine, auth_engine, jobs, speech=SarvamSpeech(http, None), http=http)
    async with api_client(deps) as client:
        rows = await insert_tenant(rw_engine, slug=unique("t"))
        user = await editor(client, auth_engine, rw_engine, rows.tenant_id)
        response = await client.post("/v1/voices/sample", json=SAMPLE, headers=user.headers(True))
    assert (response.status_code, response.json()["code"]) == (503, "speech_unavailable")
