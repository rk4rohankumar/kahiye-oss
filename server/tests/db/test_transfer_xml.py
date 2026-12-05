import time
from urllib.parse import urlencode

import pytest
from engine_harness import (
    CALL_UUID,
    VOICE_BASE,
    SeededTenant,
    answered_call,
    engine_client,
    engine_deps,
    engine_settings,
    seed_inbound_tenant,
)
from factories import heartbeat
from plivo_forms import answer_form, sign_post, sign_upgrade
from sqlalchemy import select

from kahiye.contracts import CallTokenClaims
from kahiye.core.db import tenant_tx
from kahiye.core.kms import LocalKms
from kahiye.core.models.runtime import Call
from kahiye.core.tokens import mint_token
from kahiye.engine.tools.builtins import commit_next_action
from kahiye.telephony.plivo.xml import transfer_dial_xml

KMS = LocalKms(bytes(range(32)))
ACTION = {"kind": "transfer", "label": "Front desk", "e164": "+919000000005", "caller_id_e164": "+919000000001"}
QUERY = {"CallUUID": CALL_UUID, "From": "919000000002", "To": "919000000001", "Direction": "inbound"}


@pytest.fixture
async def deps(pg):
    async with engine_deps(engine_settings(pg)) as deps:
        yield deps


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    await heartbeat(rw_engine, "local", cap=6)
    return await seed_inbound_tenant(rw_engine, KMS)


async def answered(deps) -> CallTokenClaims:
    _, claims = await answered_call(deps, call_uuid=CALL_UUID)
    return claims


def token(deps, claims: CallTokenClaims, *, ttl_s: int = 60, now: float | None = None) -> str:
    stamp = time.time() if now is None else now
    return mint_token(
        deps.settings, call_id=claims.call_id, tenant_id=claims.tenant_id, purpose="callback", ttl_s=ttl_s, now=stamp
    )


async def get(deps, path: str, *, plivo_token: str = "plivo-test-token"):
    query = urlencode(QUERY)
    headers = sign_upgrade(f"{VOICE_BASE}{path}?{query}", token=plivo_token)
    async with engine_client(deps) as client:
        return await client.get(f"{path}?{query}", headers=headers)


async def test_transfer_xml_route_serves_the_committed_target(deps, tenant):
    claims = await answered(deps)
    await commit_next_action(deps.db, tenant_id=claims.tenant_id, call_id=claims.call_id, action=ACTION)
    path = f"/plivo/transfer-xml/{token(deps, claims)}"
    response = await get(deps, path)
    expected = transfer_dial_xml("+919000000001", "+919000000005")
    assert (response.status_code, response.text, response.headers["content-type"]) == (
        200,
        expected,
        "application/xml",
    )
    form = answer_form(CALL_UUID)
    async with engine_client(deps) as client:
        posted = await client.post(path, data=form, headers=sign_post(VOICE_BASE + path, form))
    assert (posted.status_code, posted.text) == (200, expected)


async def test_transfer_xml_route_is_404_until_an_action_is_committed(deps, tenant):
    claims = await answered(deps)
    response = await get(deps, f"/plivo/transfer-xml/{token(deps, claims)}")
    assert (response.status_code, response.text) == (404, "")


async def test_a_cleared_action_is_sql_null_and_the_route_is_404_again(deps, tenant):
    claims = await answered(deps)
    await commit_next_action(deps.db, tenant_id=claims.tenant_id, call_id=claims.call_id, action=ACTION)
    await commit_next_action(deps.db, tenant_id=claims.tenant_id, call_id=claims.call_id, action=None)
    async with tenant_tx(deps.db, claims.tenant_id) as conn:
        stored = await conn.scalar(select(Call.next_action.is_(None)).where(Call.id == claims.call_id))
    response = await get(deps, f"/plivo/transfer-xml/{token(deps, claims)}")
    assert (stored, response.status_code) == (True, 404)


async def test_transfer_xml_route_refuses_bad_token_expired_token_and_bad_signature(deps, tenant):
    claims = await answered(deps)
    await commit_next_action(deps.db, tenant_id=claims.tenant_id, call_id=claims.call_id, action=ACTION)
    expired = token(deps, claims, ttl_s=1, now=time.time() - 60)
    assert (await get(deps, "/plivo/transfer-xml/v1.bad.token")).status_code == 403
    assert (await get(deps, f"/plivo/transfer-xml/{expired}")).status_code == 410
    forged = await get(deps, f"/plivo/transfer-xml/{token(deps, claims)}", plivo_token="wrong-token")
    assert forged.status_code == 403
