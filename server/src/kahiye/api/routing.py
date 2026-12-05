"""Routing rules (§7.6): read, versioned replace, history and the field catalogue for the editor."""

from fastapi import APIRouter

from kahiye.api.configs import Deps, IfMatch, Reader, Writer, revision
from kahiye.api.errors import ApiError
from kahiye.callee.contacts import load_defs
from kahiye.contracts.routing import RoutingField, RuleSetPut, RuleSetRevision, RuleSetView
from kahiye.core.db import tenant_tx
from kahiye.routing.catalogue import field_catalogue
from kahiye.tenants.routing_rules import RulesetMismatch, RulesInvalid, get_rules, replace_rules, rules_history


async def read_rules(deps: Deps, caller: Reader) -> RuleSetView:
    return await get_rules(deps.db, caller.tenant_id)


async def put_rules(body: RuleSetPut, deps: Deps, caller: Writer, if_match: IfMatch = None) -> RuleSetView:
    expected = revision(if_match, "ruleset version")
    try:
        return await replace_rules(deps.db, deps.jobs, caller.tenant_id, caller.actor, body, if_match=expected)
    except RulesetMismatch as err:
        raise ApiError(412, "ruleset_version_mismatch", str(err)) from err
    except RulesInvalid as err:
        errors = [{"loc": ["body", *issue.loc], "msg": issue.message, "type": issue.code} for issue in err.issues]
        raise ApiError(422, "validation_failed", "the rules have errors", errors) from err


async def read_history(deps: Deps, caller: Reader) -> list[RuleSetRevision]:
    return await rules_history(deps.db, caller.tenant_id)


async def read_fields(deps: Deps, caller: Reader) -> list[RoutingField]:
    async with tenant_tx(deps.db, caller.tenant_id) as conn:
        attrs = await load_defs(conn)
    return field_catalogue(attrs)


def mount(router: APIRouter) -> None:
    router.add_api_route("/routing/rules", read_rules, methods=["GET"])
    router.add_api_route("/routing/rules", put_rules, methods=["PUT"])
    router.add_api_route("/routing/rules/history", read_history, methods=["GET"])
    router.add_api_route("/routing/fields", read_fields, methods=["GET"])
