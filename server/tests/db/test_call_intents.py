import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, timedelta
from typing import Any
from uuid import UUID

import procrastinate
import psycopg
import pytest
from engine_harness import CALLEE, FIXED_NOW, SeededTenant, seed_outbound_tenant
from factories import insert_phone_number
from psycopg.rows import dict_row
from test_prepare_call import PSTN_C

from kahiye.contracts import CallCreate, Faults, TurnProfile
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms
from kahiye.core.settings import Env
from kahiye.jobs import app as jobs_app
from kahiye.outbound.intents import IntentError, IntentResult, Requester, create_call_intent, replayed, request_hash

KMS = LocalKms(bytes(range(32)))
KEY_ID = UUID("0199a6f0-0000-7000-8000-0000000000b1")
API_KEY = Requester("api_key", KEY_ID)
ROW = (
    "select direction, status, not_before, request, from_e164, to_e164, phone_number_id, requested_by_kind,"
    " requested_by_id, idempotency_key, idempotency_request_hash, is_test, contact_id from app.calls where id = %s"
)


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    app = jobs_app.with_connector(connector)
    async with app.open_async():
        yield app


@pytest.fixture
async def tenant(rw_engine) -> SeededTenant:
    return await seed_outbound_tenant(rw_engine, KMS)


async def create(
    rw_engine,
    jobs,
    tenant: SeededTenant,
    *,
    key: str = "idem-0001",
    requester: Requester = API_KEY,
    env: Env = "test",
    **body: Any,
) -> IntentResult:
    return await create_call_intent(
        rw_engine,
        jobs,
        tenant_id=tenant.tenant_id,
        body=CallCreate.model_validate({"to": CALLEE} | body),
        idempotency_key=key,
        requester=requester,
        now=FIXED_NOW,
        env=env,
    )


def row(pg, call_id: UUID) -> dict[str, Any]:
    with psycopg.connect(pg.superuser_dsn) as conn, conn.cursor(row_factory=dict_row) as cursor:
        found = cursor.execute(ROW, (call_id,)).fetchone()
    assert found is not None
    return found


def calls(pg) -> int:
    with psycopg.connect(pg.superuser_dsn) as conn:
        [(count,)] = conn.execute("select count(*) from app.calls").fetchall()
    return count


def dial_jobs(pg) -> list[tuple[Any, ...]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        query = "select task_name, queue_name, queueing_lock, status, args from procrastinate_jobs order by id"
        return conn.execute(query).fetchall()


def superuser(pg, query: Any, *params: Any) -> None:
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        conn.execute(query, params)


async def test_new_intent_is_queued_and_its_dial_deferred(pg, rw_engine, jobs, tenant):
    body = {"agent": "starter", "persona": "starter", "contact": {"external_id": "crm-42"}, "variables": {"n": 1}}
    result = await create(rw_engine, jobs, tenant, **body)
    assert (result.created, result.accepted.status, result.accepted.not_before) == (True, "queued", FIXED_NOW)
    found = row(pg, result.accepted.id)
    assert found == {
        "direction": "outbound",
        "status": "queued",
        "not_before": FIXED_NOW,
        "request": {
            "source": "api",
            "agent": "starter",
            "persona": "starter",
            "contact_external_id": "crm-42",
            "variables": {"n": 1},
        },
        "from_e164": "+919000000001",
        "to_e164": CALLEE,
        "phone_number_id": tenant.phone_number_id,
        "requested_by_kind": "api_key",
        "requested_by_id": KEY_ID,
        "idempotency_key": "idem-0001",
        "idempotency_request_hash": request_hash(CallCreate.model_validate({"to": CALLEE} | body)),
        "is_test": False,
        "contact_id": None,
    }
    call_id, tenant_id = str(result.accepted.id), str(tenant.tenant_id)
    assert dial_jobs(pg) == [
        ("dial", "dialer", f"dial:{call_id}", "todo", {"call_id": call_id, "tenant_id": tenant_id})
    ]


async def test_future_intent_gets_no_job(pg, rw_engine, jobs, tenant):
    later = FIXED_NOW + timedelta(hours=2)
    result = await create(rw_engine, jobs, tenant, not_before=later.isoformat())
    assert (result.accepted.not_before, row(pg, result.accepted.id)["not_before"]) == (later, later)
    assert dial_jobs(pg) == []


async def test_past_not_before_is_due_now(pg, rw_engine, jobs, tenant):
    earlier = FIXED_NOW - timedelta(hours=1)
    result = await create(rw_engine, jobs, tenant, not_before=earlier.isoformat())
    assert row(pg, result.accepted.id)["not_before"] == earlier
    assert [job[0] for job in dial_jobs(pg)] == ["dial"]


async def test_same_key_same_body_returns_the_original(pg, rw_engine, jobs, tenant):
    first = await create(rw_engine, jobs, tenant, variables={"a": 1})
    superuser(pg, "update app.calls set status = 'dialing' where id = %s", first.accepted.id)
    again = await create(rw_engine, jobs, tenant, variables={"a": 1})
    assert (again.created, again.accepted.id, again.accepted.status) == (False, first.accepted.id, "dialing")
    assert (calls(pg), len(dial_jobs(pg))) == (1, 1)


async def test_replay_returns_not_before_in_utc_whatever_the_session_time_zone(rw_engine, jobs, tenant):
    first = await create(rw_engine, jobs, tenant)
    digest = request_hash(CallCreate.model_validate({"to": CALLEE}))
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.exec_driver_sql("set local time zone 'Asia/Kolkata'")
        again = await replayed(conn, "idem-0001", digest)
    assert again is not None
    assert (again.accepted.not_before, again.accepted.not_before.tzinfo) == (first.accepted.not_before, UTC)


async def test_same_key_different_body_is_409(pg, rw_engine, jobs, tenant):
    await create(rw_engine, jobs, tenant, variables={"a": 1})
    with pytest.raises(IntentError) as refused:
        await create(rw_engine, jobs, tenant, variables={"a": 2})
    assert (refused.value.status, refused.value.code) == (409, "idempotency_key_reused")
    assert calls(pg) == 1


async def test_concurrent_same_key_creates_one_row(pg, rw_engine, jobs, tenant):
    results = await asyncio.gather(*(create(rw_engine, jobs, tenant) for _ in range(4)))
    assert sorted(result.created for result in results) == [False, False, False, True]
    assert len({result.accepted.id for result in results}) == 1
    assert (calls(pg), len(dial_jobs(pg))) == (1, 1)


async def test_keys_are_unique_per_tenant(pg, rw_engine, jobs, tenant):
    other = await seed_outbound_tenant(rw_engine, KMS, slug="acme", number="+919000000003")
    first, second = await create(rw_engine, jobs, tenant), await create(rw_engine, jobs, other)
    assert first.created and second.created and first.accepted.id != second.accepted.id
    assert calls(pg) == 2


async def test_default_number_is_the_single_live_unpaused_number_for_the_purpose(pg, rw_engine, jobs, tenant):
    await insert_phone_number(rw_engine, tenant.tenant_id, e164="+919000000004", released=True)
    paused = await insert_phone_number(rw_engine, tenant.tenant_id, e164="+919000000005")
    superuser(pg, "update app.phone_numbers set paused_at = now() where id = %s", paused)
    other = await insert_phone_number(rw_engine, tenant.tenant_id, e164="+919000000006")
    superuser(pg, "update app.phone_numbers set purposes = '{promotional}' where id = %s", other)
    result = await create(rw_engine, jobs, tenant)
    assert row(pg, result.accepted.id)["phone_number_id"] == tenant.phone_number_id
    superuser(pg, "update app.phone_numbers set purposes = '{service}' where id = %s", other)
    with pytest.raises(IntentError) as two:
        await create(rw_engine, jobs, tenant, key="idem-0002")
    superuser(pg, "update app.phone_numbers set paused_at = now() where tenant_id = %s", tenant.tenant_id)
    with pytest.raises(IntentError) as none:
        await create(rw_engine, jobs, tenant, key="idem-0003")
    assert [(e.value.status, e.value.code) for e in (two, none)] == [(422, "from_number_required")] * 2
    explicit = await create(rw_engine, jobs, tenant, key="idem-0004", from_number_id=str(paused))
    assert row(pg, explicit.accepted.id)["from_e164"] == "+919000000005"


async def test_explicit_unknown_or_released_number_is_404(pg, rw_engine, jobs, tenant):
    released = await insert_phone_number(rw_engine, tenant.tenant_id, e164="+919000000004", released=True)
    for number_id in (new_id(), released):
        with pytest.raises(IntentError) as refused:
            await create(rw_engine, jobs, tenant, from_number_id=str(number_id))
        assert (refused.value.status, refused.value.code) == (404, "number_not_found")
    assert calls(pg) == 0


async def test_unknown_agent_or_persona_is_404(pg, rw_engine, jobs, tenant):
    refusals: list[tuple[dict[str, Any], str]] = [
        ({"agent": "nobody"}, "agent_not_found"),
        ({"agent": "starter", "persona": "nobody"}, "persona_not_found"),
    ]
    for body, code in refusals:
        with pytest.raises(IntentError) as refused:
            await create(rw_engine, jobs, tenant, **body)
        assert (refused.value.status, refused.value.code) == (404, code)
    assert calls(pg) == 0


async def test_persona_without_agent_is_422(pg, rw_engine, jobs, tenant):
    with pytest.raises(IntentError) as refused:
        await create(rw_engine, jobs, tenant, persona="starter")
    assert (refused.value.status, refused.value.code) == (422, "persona_without_agent")
    assert refused.value.errors == [
        {"loc": ["body", "persona"], "msg": "a persona needs an agent", "type": "persona_without_agent"}
    ]
    assert calls(pg) == 0


async def test_agent_without_outbound_is_422(pg, rw_engine, jobs, tenant):
    version_id = new_id()
    superuser(
        pg,
        "insert into app.agent_versions (id, tenant_id, agent_id, version_no, config, config_hash)"
        """ select %s, tenant_id, agent_id, 2, jsonb_set(config, '{directions}', '["inbound"]'), config_hash"""
        " from app.agent_versions",
        version_id,
    )
    superuser(pg, "update app.agents set current_version_id = %s", version_id)
    with pytest.raises(IntentError) as refused:
        await create(rw_engine, jobs, tenant)
    assert (refused.value.status, refused.value.code) == (422, "agent_not_outbound")


@pytest.mark.parametrize("env", ["staging", "prod"])
@pytest.mark.parametrize(
    "variables",
    [{"_faults": {"lookup_hang": True}}, {"_turn_profile_override": PSTN_C}],
    ids=["faults", "override"],
)
async def test_faults_and_override_refused_in_staging_and_prod_for_external_tenants(
    pg, rw_engine, jobs, tenant, env, variables
):
    with pytest.raises(IntentError) as refused:
        await create(rw_engine, jobs, tenant, env=env, variables=variables)
    assert (refused.value.status, refused.value.code, refused.value.message) == (
        422,
        "faults_not_allowed",
        "fault injection is not allowed for this tenant",
    )
    assert (calls(pg), dial_jobs(pg)) == (0, [])


@pytest.mark.parametrize("env", ["dev", "test"])
async def test_faults_allowed_in_dev_and_test(pg, rw_engine, jobs, tenant, env):
    result = await create(rw_engine, jobs, tenant, env=env, variables={"_faults": {"llm_ttft_delay_s": 5}})
    assert result.created
    assert row(pg, result.accepted.id)["request"]["faults"]["llm_ttft_delay_s"] == 5


async def test_faults_allowed_for_an_internal_tenant_in_prod(pg, rw_engine, jobs, tenant):
    superuser(pg, "update app.tenants set internal = true where id = %s", tenant.tenant_id)
    result = await create(rw_engine, jobs, tenant, env="prod", variables={"_faults": {"llm_ttft_delay_s": 5}})
    assert (result.created, calls(pg)) == (True, 1)


async def test_reserved_keys_are_stored_as_request_fields_never_as_variables(pg, rw_engine, jobs, tenant):
    override = PSTN_C | {"silence": PSTN_C["silence"] | {"idle_timeout_s": 2}}
    variables = {"name": "Asha", "_faults": {"stt_fail_after_s": 20}, "_turn_profile_override": override}
    result = await create(rw_engine, jobs, tenant, variables=variables)
    request = row(pg, result.accepted.id)["request"]
    assert request["variables"] == {"name": "Asha"}
    assert request["faults"] == Faults(stt_fail_after_s=20).model_dump(mode="json")
    assert request["turn_profile_override"] == TurnProfile.model_validate(override).model_dump(mode="json")
    again = await create(rw_engine, jobs, tenant, variables=variables)
    assert (again.created, again.accepted.id) == (False, result.accepted.id)


async def test_frozen_tenant_is_refused_before_the_row(pg, rw_engine, jobs):
    tenant = await seed_outbound_tenant(rw_engine, KMS, status="frozen")
    with pytest.raises(IntentError) as refused:
        await create(rw_engine, jobs, tenant)
    assert (refused.value.status, refused.value.code) == (403, "tenant_frozen")
    assert (calls(pg), dial_jobs(pg)) == (0, [])


async def test_system_requester_is_recorded(pg, rw_engine, jobs, tenant):
    result = await create(rw_engine, jobs, tenant, requester=Requester("system", None))
    found = row(pg, result.accepted.id)
    assert (found["requested_by_kind"], found["requested_by_id"]) == ("system", None)
