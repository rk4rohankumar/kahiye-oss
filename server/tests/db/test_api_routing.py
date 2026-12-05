import asyncio
from collections.abc import AsyncIterator
from uuid import UUID

import procrastinate
import pytest
from api_harness import ApiClient, api_client, make_api_deps, sign_in, unique
from routing_world import agent_json, new_tenant, open_jobs, publish
from sqlalchemy import insert

from kahiye.api.permissions import Role
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import ContactAttribute, RoutingRuleRow
from kahiye.tenants.api_keys import create_api_key
from kahiye.tenants.service import TenantIds

RULES = "/v1/routing/rules"
FOUND = {"field": "callee.found", "op": "eq", "value": True}
INBOUND = {"field": "call.direction", "op": "eq", "value": "inbound"}


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    async for app in open_jobs(pg.app_rw_dsn):
        yield app


@pytest.fixture
async def api(pg, rw_engine, auth_engine, jobs) -> AsyncIterator[ApiClient]:
    async with api_client(make_api_deps(pg, rw_engine, auth_engine, jobs)) as client:
        yield client


@pytest.fixture
async def tenant(rw_engine) -> TenantIds:
    return await new_tenant(rw_engine)


async def session(api: ApiClient, auth_engine, rw_engine, tenant: TenantIds, role: Role) -> dict[str, str]:
    who = await sign_in(
        api,
        auth_engine,
        rw_engine,
        email=f"{role}@x.test",
        role=role,
        tenant_id=tenant.tenant_id,
    )
    return who.headers(True)


@pytest.fixture
async def editor_session(api, auth_engine, rw_engine, tenant) -> dict[str, str]:
    return await session(api, auth_engine, rw_engine, tenant, "editor")


@pytest.fixture
async def viewer_session(api, auth_engine, rw_engine, tenant) -> dict[str, str]:
    return await session(api, auth_engine, rw_engine, tenant, "viewer")


def body(tenant: TenantIds, *rules: dict, default: UUID | None = None) -> dict:
    return {"rules": list(rules), "default_agent_id": str(default or tenant.agent_id)}


def rule(name: str, agent_id: UUID, conditions: dict = FOUND, **kw) -> dict:
    return {"name": name, "conditions": conditions, "agent_id": str(agent_id)} | kw


async def put(api: ApiClient, headers: dict[str, str], payload: dict, version: int | None):
    extra = {} if version is None else {"If-Match": str(version)}
    return await api.put(RULES, json=payload, headers=headers | extra)


async def test_get_starts_empty_at_version_zero(api, editor_session, tenant):
    response = await api.get(RULES, headers=editor_session)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "ruleset_version": 0,
        "rules": [],
        "default_agent_id": str(tenant.agent_id),
        "warnings": [],
    }
    assert (await api.get(f"/api{RULES}", headers=editor_session)).status_code == 200


async def test_stale_if_match_is_412(api, editor_session, tenant):
    payload = body(tenant, rule("a", tenant.agent_id))
    assert (await put(api, editor_session, payload, 0)).status_code == 200
    stale = await put(api, editor_session, body(tenant, rule("b", tenant.agent_id)), 0)
    assert stale.status_code == 412
    assert stale.json()["code"] == "ruleset_version_mismatch"
    current = (await api.get(RULES, headers=editor_session)).json()
    assert current["ruleset_version"] == 1 and [r["name"] for r in current["rules"]] == ["a"]


async def test_concurrent_saves_with_one_version_let_exactly_one_win(api, editor_session, tenant):
    saves = [put(api, editor_session, body(tenant, rule(name, tenant.agent_id)), 0) for name in ("a", "b")]
    responses = await asyncio.gather(*saves)
    assert sorted(r.status_code for r in responses) == [200, 412]
    loser = next(r for r in responses if r.status_code == 412)
    assert loser.json()["code"] == "ruleset_version_mismatch"
    assert (await api.get(RULES, headers=editor_session)).json()["ruleset_version"] == 1


async def test_missing_if_match_is_428(api, editor_session, tenant):
    missing = await put(api, editor_session, body(tenant), None)
    assert missing.status_code == 428 and missing.json()["code"] == "if_match_required"
    garbled = await api.put(RULES, json=body(tenant), headers=editor_session | {"If-Match": "abc"})
    assert garbled.status_code == 422
    assert garbled.json() == {"code": "validation_failed", "message": "If-Match must be a ruleset version number"}


async def test_invalid_rule_is_422_with_loc(api, editor_session, tenant):
    cond = {"all": [FOUND, {"field": "callee.language", "op": "gt", "value": "hi"}]}
    response = await put(api, editor_session, body(tenant, rule("bad", tenant.agent_id, cond)), 0)
    assert response.status_code == 422, response.text
    found = response.json()
    assert found["code"] == "validation_failed"
    assert [(e["loc"], e["type"]) for e in found["errors"]] == [
        (["body", "rules", 0, "conditions", "all", 1, "op"], "op_not_allowed")
    ]
    assert (await api.get(RULES, headers=editor_session)).json()["ruleset_version"] == 0


async def test_value_shape_422_points_at_the_leaf_in_a_negated_group(api, editor_session, tenant):
    cond = {"all": [FOUND, {"not": {"any": [INBOUND, {"field": "callee.language", "op": "in", "value": []}]}}]}
    response = await put(api, editor_session, body(tenant, rule("bad", tenant.agent_id, cond)), 0)
    assert response.status_code == 422, response.text
    assert [e["loc"] for e in response.json()["errors"]] == [
        ["body", "rules", 0, "conditions", "all", 1, "not", "any", 1, "value"]
    ]


async def test_direction_warning_is_returned_not_refused(api, editor_session, rw_engine, jobs, tenant):
    inbound = await publish(
        rw_engine, jobs, tenant.tenant_id, "agent", "desk", agent_json(tenant.persona_id, directions=("inbound",))
    )
    response = await put(api, editor_session, body(tenant, rule("desk", inbound)), 0)
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["ruleset_version"] == 1
    assert [(w["loc"], w["code"], w["severity"]) for w in view["warnings"]] == [
        (["rules", 0, "conditions"], "rule_agent_direction_mismatch", "warning")
    ]
    limited = await put(api, editor_session, body(tenant, rule("desk", inbound, INBOUND)), 1)
    assert limited.json()["warnings"] == []


async def test_default_agent_change_requires_both_directions(api, editor_session, rw_engine, jobs, tenant):
    inbound = await publish(
        rw_engine, jobs, tenant.tenant_id, "agent", "desk", agent_json(tenant.persona_id, directions=("inbound",))
    )
    refused = await put(api, editor_session, body(tenant, default=inbound), 0)
    assert refused.status_code == 422
    assert [(e["loc"], e["type"]) for e in refused.json()["errors"]] == [
        (["body", "default_agent_id"], "default_not_runnable")
    ]
    both = await publish(rw_engine, jobs, tenant.tenant_id, "agent", "main", agent_json(tenant.persona_id))
    moved = await put(api, editor_session, body(tenant, default=both), 0)
    assert moved.status_code == 200 and moved.json()["default_agent_id"] == str(both)


async def test_history_lists_before_and_after_and_restores(api, editor_session, auth_engine, rw_engine, tenant):
    before = body(tenant, rule("a", tenant.agent_id), rule("b", tenant.agent_id, INBOUND))
    assert (await put(api, editor_session, before, 0)).status_code == 200
    key = await create_api_key(rw_engine, tenant.tenant_id, name="ci deploy", scopes=("config:write",), env="test")
    after = body(tenant, rule("c", tenant.agent_id))
    assert (await put(api, {"Authorization": f"Bearer {key.token}"}, after, 1)).status_code == 200

    staff = await sign_in(
        api, auth_engine, rw_engine, email="staff@x.test", role=None, tenant_id=tenant.tenant_id, platform_admin=True
    )
    assert (await put(api, staff.headers(True), after, 2)).status_code == 200

    history = (await api.get(f"{RULES}/history", headers=editor_session)).json()
    assert [(h["ruleset_version"], h["actor_kind"], h["actor_label"]) for h in history] == [
        (3, "platform_admin", "Kahiye support"),
        (2, "api_key", "ci deploy"),
        (1, "user", "editor@x.test"),
    ]
    assert "staff@x.test" not in str(history)
    assert [r["name"] for r in history[2]["rules"]] == ["a", "b"]
    restore = {"rules": history[2]["rules"], "default_agent_id": history[2]["default_agent_id"]}
    restored = await put(api, editor_session, restore, 3)
    assert restored.status_code == 200, restored.text
    assert restored.json()["ruleset_version"] == 4
    assert [r["name"] for r in restored.json()["rules"]] == ["a", "b"]
    assert [r["id"] for r in restored.json()["rules"]] != [None, None]


async def test_fields_include_declared_attributes(api, viewer_session, rw_engine, tenant):
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(
            insert(ContactAttribute).values(
                id=new_id(), tenant_id=tenant.tenant_id, key="tier", type="enum", enum_values=["gold"], label="Tier"
            )
        )
    response = await api.get("/v1/routing/fields", headers=viewer_session)
    assert response.status_code == 200, response.text
    fields = {f["field"]: f for f in response.json()}
    assert fields["callee.attributes.tier"] == {
        "field": "callee.attributes.tier",
        "type": "enum",
        "ops": ["eq", "neq", "in", "not_in", "exists", "missing"],
        "enum_values": ["gold"],
        "label": "Tier",
    }
    assert {"call.direction", "call.local_time", "call.weekday"} <= fields.keys()
    assert (await api.get(f"{RULES}/history", headers=viewer_session)).json() == []


async def test_viewers_cannot_write_and_rule_ids_from_elsewhere_are_replaced(
    api, editor_session, viewer_session, rw_engine, tenant
):
    refused = await put(api, viewer_session, body(tenant), 0)
    assert refused.status_code == 403
    other, elsewhere = await new_tenant(rw_engine, slug=unique("other")), new_id()
    async with tenant_tx(rw_engine, other.tenant_id) as conn:
        await conn.execute(
            insert(RoutingRuleRow).values(
                id=elsewhere,
                tenant_id=other.tenant_id,
                position=1,
                name="theirs",
                conditions=FOUND,
                agent_id=other.agent_id,
            )
        )
    saved = await put(api, editor_session, body(tenant, rule("a", tenant.agent_id, id=str(elsewhere))), 0)
    assert saved.status_code == 200
    assert saved.json()["rules"][0]["id"] != str(elsewhere)
