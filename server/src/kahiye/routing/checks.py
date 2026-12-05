from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any
from uuid import UUID

from kahiye.contracts.contacts import ContactAttributeDef
from kahiye.contracts.routing import AllOf, AnyOf, Condition, Leaf, NotOf, RoutingField, RoutingRule, RuleIssue
from kahiye.routing.catalogue import field_catalogue
from kahiye.routing.conditions import DATE_RE, TIME_RE
from kahiye.routing.types import AgentFacts, PersonaFacts

BOTH_DIRECTIONS = frozenset({"inbound", "outbound"})
DIRECTION = "call.direction"

Loc = list[str | int]


def _error(loc: Loc, code: str, message: str) -> RuleIssue:
    return RuleIssue(loc=loc, code=code, message=message, severity="error")


def _valid_date(v: str) -> bool:
    try:
        date.fromisoformat(v)
    except ValueError:
        return False
    return True


def _fits(value: Any, field: RoutingField) -> bool:
    match field.type:
        case "number":
            return isinstance(value, int | float) and not isinstance(value, bool)
        case "boolean":
            return isinstance(value, bool)
        case "date":
            return isinstance(value, str) and DATE_RE.match(value) is not None and _valid_date(value)
        case "time":
            return isinstance(value, str) and TIME_RE.match(value) is not None
        case _:
            return isinstance(value, str)


def _values(leaf: Leaf) -> list[Any]:
    if leaf.op in ("exists", "missing"):
        return []
    return list(leaf.value) if isinstance(leaf.value, list) else [leaf.value]


def _check_leaf(leaf: Leaf, loc: Loc, fields: Mapping[str, RoutingField]) -> list[RuleIssue]:
    field = fields.get(leaf.field)
    if field is None:
        return [_error([*loc, "field"], "unknown_field", f"Unknown field {leaf.field}.")]
    if leaf.op not in field.ops:
        return [_error([*loc, "op"], "op_not_allowed", f"{leaf.op} is not allowed on {field.type} field {leaf.field}.")]
    values = _values(leaf)
    if not all(_fits(v, field) for v in values):
        return [_error([*loc, "value"], "value_type", f"Values of {leaf.field} must be of type {field.type}.")]
    if field.enum_values is not None and (unknown := [v for v in values if v not in field.enum_values]):
        return [_error([*loc, "value"], "enum_value_unknown", f"{unknown[0]} is not a value of {leaf.field}.")]
    if _empty_range(leaf.op, values):
        message = f"The range for {leaf.field} is empty, so this condition never matches."
        return [RuleIssue(loc=[*loc, "value"], code="condition_never_matches", message=message, severity="warning")]
    return []


def _empty_range(op: str, values: list[Any]) -> bool:
    """`time_between` with equal ends and `between` with low > high can never match (wrapping times can)."""
    if op == "time_between":
        return values[0] == values[1]
    return op == "between" and values[0] > values[1]


def _check_condition(cond: Condition, loc: Loc, fields: Mapping[str, RoutingField]) -> list[RuleIssue]:
    match cond:
        case Leaf():
            return _check_leaf(cond, loc, fields)
        case AllOf():
            return [i for n, c in enumerate(cond.all) for i in _check_condition(c, [*loc, "all", n], fields)]
        case AnyOf():
            return [i for n, c in enumerate(cond.any) for i in _check_condition(c, [*loc, "any", n], fields)]
        case NotOf():
            return _check_condition(cond.not_, [*loc, "not"], fields)


def _limits_direction(cond: Condition, directions: frozenset[str]) -> bool:
    tops = cond.all if isinstance(cond, AllOf) else [cond]
    for leaf in tops:
        if not isinstance(leaf, Leaf) or leaf.field != DIRECTION:
            continue
        if leaf.op == "eq" and leaf.value in directions:
            return True
        if leaf.op == "in" and isinstance(leaf.value, list) and leaf.value and set(leaf.value) <= directions:
            return True
    return False


def _published(facts: AgentFacts | PersonaFacts | None) -> bool:
    return facts is not None and facts.version_id is not None


def check_rules(
    rules: Sequence[RoutingRule],
    *,
    attrs: Sequence[ContactAttributeDef],
    agents: Mapping[UUID, AgentFacts],
    personas: Mapping[UUID, PersonaFacts],
    default_agent_id: UUID,
) -> list[RuleIssue]:
    fields = {f.field: f for f in field_catalogue(attrs)}
    issues: list[RuleIssue] = []
    seen: set[str] = set()
    for i, rule in enumerate(rules):
        loc: Loc = ["rules", i]
        if rule.name in seen:
            issues.append(_error([*loc, "name"], "duplicate_rule_name", f"Another rule is already named {rule.name}."))
        seen.add(rule.name)
        issues += _check_condition(rule.conditions, [*loc, "conditions"], fields)
        agent = agents.get(rule.agent_id)
        if not _published(agent):
            issues.append(_error([*loc, "agent_id"], "agent_not_published", "The agent has no published version."))
        if rule.persona_id is not None and not _published(personas.get(rule.persona_id)):
            message = "The persona has no published version."
            issues.append(_error([*loc, "persona_id"], "persona_not_published", message))
        if agent is not None and not BOTH_DIRECTIONS <= agent.directions:
            if not _limits_direction(rule.conditions, agent.directions):
                issues.append(
                    RuleIssue(
                        loc=[*loc, "conditions"],
                        code="rule_agent_direction_mismatch",
                        message=f"Agent {agent.slug} takes only {', '.join(sorted(agent.directions)) or 'no'} calls; "
                        f"add a {DIRECTION} condition so other calls skip this rule.",
                        severity="warning",
                    )
                )
    default = agents.get(default_agent_id)
    if default is None or default.version_id is None or not BOTH_DIRECTIONS <= default.directions:
        issues.append(
            _error(
                ["default_agent_id"],
                "default_not_runnable",
                "The default agent needs a published version that takes inbound and outbound calls.",
            )
        )
    return issues
