"""The tenant's routing rules (§7.6): versioned replace with checks, history from the audit log, prerender trigger."""

from collections.abc import Iterable
from typing import Any
from uuid import UUID

import procrastinate
from sqlalchemy import and_, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.callsetup.catalog import load_routing_catalog
from kahiye.contracts.routing import RoutingRule, RuleIssue, RuleSetPut, RuleSetRevision, RuleSetView
from kahiye.core.audit import Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.auth import User
from kahiye.core.models.config import RoutingRuleRow
from kahiye.core.models.tenancy import ApiKey, AuditLog, Tenant
from kahiye.jobs.audio import defer_prerender
from kahiye.routing import RoutingCatalog
from kahiye.routing.checks import check_rules

REPLACED = "routing.rules_replaced"
SUPPORT_LABEL = "Kahiye support"


class RulesetMismatch(Exception):
    def __init__(self, current: int):
        super().__init__(f"the rules are at version {current}; reload them and save again")
        self.current = current


class RulesInvalid(Exception):
    def __init__(self, issues: list[RuleIssue]):
        super().__init__("the rules have errors")
        self.issues = issues


def _check(catalog: RoutingCatalog, rules: Iterable[RoutingRule], default_agent_id: UUID) -> list[RuleIssue]:
    return check_rules(
        list(rules),
        attrs=list(catalog.attrs.values()),
        agents=catalog.agents,
        personas=catalog.personas,
        default_agent_id=default_agent_id,
    )


def _pairs(catalog: RoutingCatalog, rules: Iterable[RoutingRule]) -> set[tuple[UUID, UUID | None]]:
    """Voiced pairs with a missing persona resolved to the agent's default persona."""

    def persona(rule: RoutingRule) -> UUID | None:
        agent = catalog.agents.get(rule.agent_id)
        return rule.persona_id or (agent.default_persona_id if agent is not None else None)

    return {(rule.agent_id, persona(rule)) for rule in rules}


def _prerendered(catalog: RoutingCatalog) -> set[tuple[UUID, UUID | None]]:
    """Pairs already covered: the current rules, and every published agent's default persona (publish renders it)."""
    defaults = {(a.agent_id, a.default_persona_id) for a in catalog.agents.values() if a.version_id is not None}
    return _pairs(catalog, catalog.rules) | defaults


def _unique_ids(rules: Iterable[RoutingRule], known: set[UUID | None]) -> list[RoutingRule]:
    """Keeps a given id only if it is one of the tenant's current rules and only on its first use."""
    seen: set[UUID] = set()
    kept: list[RoutingRule] = []
    for rule in rules:
        keep = rule.id is not None and rule.id in known and rule.id not in seen
        rule_id = rule.id if keep and rule.id is not None else new_id()
        seen.add(rule_id)
        kept.append(rule.model_copy(update={"id": rule_id}))
    return kept


def _dump(version: int, rules: Iterable[RoutingRule], default_agent_id: UUID) -> dict[str, Any]:
    put = RuleSetPut(rules=list(rules), default_agent_id=default_agent_id)
    return {"ruleset_version": version, **put.model_dump(mode="json")}


async def get_rules(db: AsyncEngine, tenant_id: UUID) -> RuleSetView:
    """The stored rules; `warnings` holds every issue the checks find now (an agent unpublished since is an error)."""
    async with tenant_tx(db, tenant_id) as conn:
        catalog = await load_routing_catalog(conn, tenant_id)
    return RuleSetView(
        ruleset_version=catalog.ruleset_version,
        rules=list(catalog.rules),
        default_agent_id=catalog.tenant_default_agent_id,
        warnings=_check(catalog, catalog.rules, catalog.tenant_default_agent_id),
    )


async def replace_rules(
    db: AsyncEngine, jobs: procrastinate.App, tenant_id: UUID, actor: Actor, body: RuleSetPut, *, if_match: int
) -> RuleSetView:
    async with tenant_tx(db, tenant_id) as conn:
        current = await conn.scalar(select(Tenant.ruleset_version).where(Tenant.id == tenant_id).with_for_update())
        if current != if_match:
            raise RulesetMismatch(int(current or 0))
        catalog = await load_routing_catalog(conn, tenant_id)
        issues = _check(catalog, body.rules, body.default_agent_id)
        if errors := [issue for issue in issues if issue.severity == "error"]:
            raise RulesInvalid(errors)
        rules = _unique_ids(body.rules, {rule.id for rule in catalog.rules})
        await conn.execute(delete(RoutingRuleRow).where(RoutingRuleRow.tenant_id == tenant_id))
        if rules:
            await conn.execute(
                insert(RoutingRuleRow),
                [
                    {
                        "id": rule.id,
                        "tenant_id": tenant_id,
                        "position": position,
                        "name": rule.name,
                        "enabled": rule.enabled,
                        "conditions": rule.model_dump(mode="json")["conditions"],
                        "agent_id": rule.agent_id,
                        "persona_id": rule.persona_id,
                        "variables": rule.variables,
                    }
                    for position, rule in enumerate(rules, start=1)
                ],
            )
        version = catalog.ruleset_version + 1
        await conn.execute(
            update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(default_agent_id=body.default_agent_id, ruleset_version=version)
        )
        await write_audit(
            conn,
            tenant_id,
            actor,
            REPLACED,
            "routing_rules",
            str(tenant_id),
            before=_dump(catalog.ruleset_version, catalog.rules, catalog.tenant_default_agent_id),
            after=_dump(version, rules, body.default_agent_id),
        )
    if _pairs(catalog, rules) - _prerendered(catalog):
        await defer_prerender(jobs, tenant_id)
    return RuleSetView(
        ruleset_version=version,
        rules=rules,
        default_agent_id=body.default_agent_id,
        warnings=[issue for issue in issues if issue.severity == "warning"],
    )


def _label(kind: str, email: str | None, key_name: str | None) -> str | None:
    """Staff emails never reach tenant readers: platform admins show as support."""
    match kind:
        case "user":
            return email
        case "platform_admin":
            return SUPPORT_LABEL
        case "api_key":
            return key_name
        case _:
            return None


async def rules_history(db: AsyncEngine, tenant_id: UUID, limit: int = 20) -> list[RuleSetRevision]:
    """One revision per replacement, newest first: the rules it saved, when, and by whom."""
    query = (
        select(AuditLog.created_at, AuditLog.actor_kind, AuditLog.after, User.email, ApiKey.name)
        .outerjoin(User, and_(AuditLog.actor_kind == "user", User.id == AuditLog.actor_id))
        .outerjoin(ApiKey, and_(AuditLog.actor_kind == "api_key", ApiKey.id == AuditLog.actor_id))
        .where(AuditLog.action == REPLACED)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(limit)
    )
    async with tenant_tx(db, tenant_id) as conn:
        rows = (await conn.execute(query)).all()
    return [
        RuleSetRevision(
            ruleset_version=row.after["ruleset_version"],
            replaced_at=row.created_at,
            actor_kind=row.actor_kind,
            actor_label=_label(row.actor_kind, row.email, row.name),
            rules=row.after["rules"],
            default_agent_id=row.after["default_agent_id"],
        )
        for row in rows
    ]
