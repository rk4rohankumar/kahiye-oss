from collections.abc import AsyncIterator
from uuid import UUID

import procrastinate
import pytest
from routing_world import JobsSpy, agent_json, draft, new_tenant, open_jobs, persona_json, publish
from sqlalchemy import select

from kahiye.callsetup.catalog import load_routing_catalog
from kahiye.contracts.routing import RoutingRule, RuleSetPut
from kahiye.core.audit import Actor
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import RoutingRuleRow
from kahiye.core.models.tenancy import AuditLog, Tenant
from kahiye.tenants import routing_rules
from kahiye.tenants.routing_rules import RulesetMismatch, RulesInvalid, get_rules, replace_rules, rules_history
from kahiye.tenants.service import TenantIds

ACTOR = Actor("api_key", new_id())
INBOUND = {"field": "call.direction", "op": "eq", "value": "inbound"}
FOUND = {"field": "callee.found", "op": "eq", "value": True}


@pytest.fixture
async def jobs(pg) -> AsyncIterator[procrastinate.App]:
    async for app in open_jobs(pg.app_rw_dsn):
        yield app


@pytest.fixture
def jobs_spy(jobs, monkeypatch) -> JobsSpy:
    spy = JobsSpy(jobs)

    async def record(app: procrastinate.App, tenant_id: UUID, *, agent_id: UUID | None = None) -> None:
        spy.prerenders.append((tenant_id, agent_id))

    monkeypatch.setattr(routing_rules, "defer_prerender", record)
    return spy


@pytest.fixture
async def tenant(rw_engine) -> TenantIds:
    return await new_tenant(rw_engine)


def rule(name: str, agent_id: UUID, persona_id: UUID | None = None, conditions=FOUND, **kw) -> RoutingRule:
    body = {"name": name, "conditions": conditions, "agent_id": agent_id, "persona_id": persona_id} | kw
    return RoutingRule.model_validate(body)


async def stored(rw_engine, tenant: TenantIds) -> list[tuple[int, str, UUID]]:
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        rows = await conn.execute(
            select(RoutingRuleRow.position, RoutingRuleRow.name, RoutingRuleRow.id).order_by(RoutingRuleRow.position)
        )
        return [(r.position, r.name, r.id) for r in rows]


async def test_put_replaces_atomically_and_bumps_version(rw_engine, jobs, tenant):
    agent = tenant.agent_id
    first = RuleSetPut(rules=[rule("a", agent), rule("b", agent)], default_agent_id=agent)
    view = await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, first, if_match=0)
    assert view.ruleset_version == 1 and [r.name for r in view.rules] == ["a", "b"]
    ids = {r.name: r.id for r in view.rules}
    assert all(isinstance(i, UUID) for i in ids.values())

    foreign = new_id()
    second = RuleSetPut(
        rules=[rule("b", agent, id=ids["b"]), rule("c", agent, id=foreign), rule("a", agent, id=ids["a"])],
        default_agent_id=agent,
    )
    view = await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, second, if_match=1)
    assert view.ruleset_version == 2
    rows = await stored(rw_engine, tenant)
    assert [(p, n) for p, n, _ in rows] == [(1, "b"), (2, "c"), (3, "a")]
    by_name = {n: i for _, n, i in rows}
    assert by_name["a"] == ids["a"] and by_name["b"] == ids["b"] and by_name["c"] != foreign
    assert await get_rules(rw_engine, tenant.tenant_id) == view

    bad = RuleSetPut(rules=[rule("x", agent), rule("x", agent)], default_agent_id=agent)
    with pytest.raises(RulesInvalid) as invalid:
        await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, bad, if_match=2)
    assert [(i.loc, i.code) for i in invalid.value.issues] == [(["rules", 1, "name"], "duplicate_rule_name")]
    with pytest.raises(RulesetMismatch) as stale:
        await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, first, if_match=1)
    assert stale.value.current == 2
    assert [(p, n) for p, n, _ in await stored(rw_engine, tenant)] == [(1, "b"), (2, "c"), (3, "a")]
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert await conn.scalar(select(Tenant.ruleset_version)) == 2


async def test_audit_rows_carry_versions_and_history_reads_them(rw_engine, jobs, tenant):
    agent = tenant.agent_id
    one = RuleSetPut(rules=[rule("a", agent)], default_agent_id=agent)
    await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, one, if_match=0)
    two = RuleSetPut(rules=[], default_agent_id=agent)
    await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, two, if_match=1)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        rows = (
            await conn.execute(
                select(AuditLog.before, AuditLog.after)
                .where(AuditLog.action == "routing.rules_replaced")
                .order_by(AuditLog.id)
            )
        ).all()
    pairs: list[tuple[dict, dict]] = [(b or {}, a or {}) for b, a in rows]
    assert [(b["ruleset_version"], a["ruleset_version"]) for b, a in pairs] == [(0, 1), (1, 2)]
    assert pairs[0][0] == {"ruleset_version": 0, "rules": [], "default_agent_id": str(agent)}
    assert [r["name"] for r in pairs[0][1]["rules"]] == ["a"]
    history = await rules_history(rw_engine, tenant.tenant_id)
    assert [(h.ruleset_version, len(h.rules), h.actor_kind, h.actor_label) for h in history] == [
        (2, 0, "api_key", None),
        (1, 1, "api_key", None),
    ]


async def test_catalog_holds_unpublished_agents_without_a_version(rw_engine, jobs, tenant):
    persona = await draft(rw_engine, tenant.tenant_id, "persona", "meera", persona_json("Meera"))
    agent = await draft(rw_engine, tenant.tenant_id, "agent", "sales", agent_json(persona, directions=("inbound",)))
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        catalog = await load_routing_catalog(conn, tenant.tenant_id)
    assert catalog.agents[agent].version_id is None
    assert catalog.agents[agent].directions == frozenset({"inbound"})
    assert catalog.agents[agent].default_persona_id == persona
    assert catalog.personas[persona].version_id is None
    assert catalog.agents[tenant.agent_id].version_id == tenant.agent_version_id
    assert catalog.personas[tenant.persona_id].locales == frozenset({"hi-IN"})
    assert (catalog.tenant_default_agent_id, catalog.tenant_timezone, catalog.ruleset_version) == (
        tenant.agent_id,
        "Asia/Kolkata",
        0,
    )
    body = RuleSetPut(rules=[rule("draft", agent)], default_agent_id=tenant.agent_id)
    with pytest.raises(RulesInvalid) as invalid:
        await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, body, if_match=0)
    assert [i.code for i in invalid.value.issues] == ["agent_not_published"]


async def test_new_agent_persona_pair_defers_prerender(rw_engine, jobs_spy, tenant):
    jobs = jobs_spy.app
    meera = await publish(rw_engine, jobs, tenant.tenant_id, "persona", "meera", persona_json("Meera"))
    agent = tenant.agent_id
    first = RuleSetPut(rules=[rule("a", agent)], default_agent_id=agent)
    await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, first, if_match=0)
    explicit_default = RuleSetPut(rules=[rule("a", agent, tenant.persona_id)], default_agent_id=agent)
    await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, explicit_default, if_match=1)
    assert jobs_spy.prerenders == []
    voiced = RuleSetPut(rules=[rule("a", agent), rule("b", agent, meera)], default_agent_id=agent)
    await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, voiced, if_match=2)
    assert jobs_spy.prerenders == [(tenant.tenant_id, None)]


async def test_reordering_existing_pairs_defers_nothing(rw_engine, jobs_spy, tenant):
    jobs = jobs_spy.app
    meera = await publish(rw_engine, jobs, tenant.tenant_id, "persona", "meera", persona_json("Meera"))
    agent = tenant.agent_id
    body = RuleSetPut(rules=[rule("a", agent), rule("b", agent, meera)], default_agent_id=agent)
    view = await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, body, if_match=0)
    jobs_spy.prerenders.clear()
    swapped = RuleSetPut(rules=list(reversed(view.rules)), default_agent_id=agent)
    await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, swapped, if_match=1)
    dropped = RuleSetPut(rules=[view.rules[1]], default_agent_id=agent)
    await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, dropped, if_match=2)
    assert jobs_spy.prerenders == []


async def test_an_id_repeated_in_one_save_is_kept_once(rw_engine, jobs, tenant):
    agent = tenant.agent_id
    view = await replace_rules(
        rw_engine,
        jobs,
        tenant.tenant_id,
        ACTOR,
        RuleSetPut(rules=[rule("a", agent)], default_agent_id=agent),
        if_match=0,
    )
    kept = view.rules[0].id
    twice = RuleSetPut(rules=[rule("a", agent, id=kept), rule("b", agent, id=kept)], default_agent_id=agent)
    saved = await replace_rules(rw_engine, jobs, tenant.tenant_id, ACTOR, twice, if_match=1)
    assert saved.rules[0].id == kept and saved.rules[1].id not in (kept, None)
    assert [(n, i == kept) for _, n, i in await stored(rw_engine, tenant)] == [("a", True), ("b", False)]
