from typing import Any
from uuid import UUID, uuid4

from kahiye.contracts.contacts import ContactAttributeDef
from kahiye.contracts.routing import RoutingRule
from kahiye.routing.checks import check_rules
from kahiye.routing.types import AgentFacts, PersonaFacts

BOTH = uuid4()
INBOUND = uuid4()
DRAFT = uuid4()
PERSONA = uuid4()
DRAFT_PERSONA = uuid4()

AGENTS = {
    BOTH: AgentFacts(BOTH, "both", uuid4(), frozenset({"inbound", "outbound"}), PERSONA, ("hi-IN",), "hi-IN"),
    INBOUND: AgentFacts(INBOUND, "in", uuid4(), frozenset({"inbound"}), PERSONA, ("hi-IN",), "hi-IN"),
    DRAFT: AgentFacts(DRAFT, "draft", None, frozenset({"inbound", "outbound"}), PERSONA, ("hi-IN",), "hi-IN"),
}
PERSONAS = {
    PERSONA: PersonaFacts(PERSONA, "p", uuid4(), frozenset({"hi-IN"})),
    DRAFT_PERSONA: PersonaFacts(DRAFT_PERSONA, "d", None, frozenset({"hi-IN"})),
}
ATTRS = [
    ContactAttributeDef(key="segment", type="string", label="Segment"),
    ContactAttributeDef(key="tier", type="enum", enum_values=["gold", "silver"], label="Tier"),
    ContactAttributeDef(key="age", type="number", label="Age"),
]


def rule(conditions: dict[str, Any], agent_id: UUID = BOTH, name: str = "r", **kw: Any) -> RoutingRule:
    return RoutingRule.model_validate({"name": name, "conditions": conditions, "agent_id": agent_id, **kw})


def check(rules: list[RoutingRule], default: UUID = BOTH) -> list[tuple[list[str | int], str, str]]:
    issues = check_rules(rules, attrs=ATTRS, agents=AGENTS, personas=PERSONAS, default_agent_id=default)
    return [(i.loc, i.code, i.severity) for i in issues]


FOUND = {"field": "callee.found", "op": "eq", "value": True}


def test_clean_rules_have_no_issues() -> None:
    assert check([rule({"all": [FOUND, {"field": "callee.attributes.tier", "op": "in", "value": ["gold"]}]})]) == []


def test_unknown_field() -> None:
    assert check([rule({"field": "callee.attributes.nope", "op": "exists"})]) == [
        (["rules", 0, "conditions", "field"], "unknown_field", "error")
    ]


def test_gt_on_a_string_attribute_is_op_not_allowed() -> None:
    cond = {"all": [FOUND, {"field": "callee.attributes.segment", "op": "gt", "value": "a"}]}
    assert check([rule(cond)]) == [(["rules", 0, "conditions", "all", 1, "op"], "op_not_allowed", "error")]


def test_value_type() -> None:
    cond = {"any": [FOUND, {"not": {"field": "callee.attributes.age", "op": "gt", "value": "old"}}]}
    assert check([rule(cond)]) == [(["rules", 0, "conditions", "any", 1, "not", "value"], "value_type", "error")]
    bad_date = {"field": "call.local_time", "op": "time_between", "value": ["9am", "17:00"]}
    assert check([rule(bad_date)]) == [(["rules", 0, "conditions", "value"], "value_type", "error")]


def test_enum_value_must_be_declared() -> None:
    cond = {"field": "callee.attributes.tier", "op": "in", "value": ["gold", "bronze"]}
    assert check([rule(cond)]) == [(["rules", 0, "conditions", "value"], "enum_value_unknown", "error")]
    day = {"field": "call.weekday", "op": "weekday_in", "value": ["monday"]}
    assert check([rule(day)]) == [(["rules", 0, "conditions", "value"], "enum_value_unknown", "error")]


def test_unpublished_agent_is_an_error() -> None:
    assert check([rule(FOUND, agent_id=DRAFT)]) == [(["rules", 0, "agent_id"], "agent_not_published", "error")]


def test_agent_missing_from_facts_is_unpublished() -> None:
    assert check([rule(FOUND, agent_id=uuid4())]) == [(["rules", 0, "agent_id"], "agent_not_published", "error")]
    assert check([rule(FOUND)], default=uuid4()) == [(["default_agent_id"], "default_not_runnable", "error")]


def test_unpublished_or_unknown_persona_is_an_error() -> None:
    for persona_id in (DRAFT_PERSONA, uuid4()):
        assert check([rule(FOUND, persona_id=persona_id)]) == [
            (["rules", 0, "persona_id"], "persona_not_published", "error")
        ]


def test_default_agent_must_take_both_directions() -> None:
    assert check([], default=INBOUND) == [(["default_agent_id"], "default_not_runnable", "error")]
    assert check([], default=DRAFT) == [(["default_agent_id"], "default_not_runnable", "error")]
    assert check([], default=BOTH) == []


def test_duplicate_rule_name() -> None:
    assert check([rule(FOUND, name="a"), rule(FOUND, name="b"), rule(FOUND, name="a")]) == [
        (["rules", 2, "name"], "duplicate_rule_name", "error")
    ]


def test_inbound_only_agent_without_direction_leaf_warns() -> None:
    assert check([rule(FOUND, agent_id=INBOUND)]) == [
        (["rules", 0, "conditions"], "rule_agent_direction_mismatch", "warning")
    ]
    nested = {"any": [{"field": "call.direction", "op": "eq", "value": "inbound"}, FOUND]}
    assert check([rule(nested, agent_id=INBOUND)]) == [
        (["rules", 0, "conditions"], "rule_agent_direction_mismatch", "warning")
    ]
    wrong = {"all": [{"field": "call.direction", "op": "in", "value": ["inbound", "outbound"]}, FOUND]}
    assert check([rule(wrong, agent_id=INBOUND)]) == [
        (["rules", 0, "conditions"], "rule_agent_direction_mismatch", "warning")
    ]


def test_inbound_only_agent_with_direction_leaf_is_clean() -> None:
    eq = {"all": [FOUND, {"field": "call.direction", "op": "eq", "value": "inbound"}]}
    assert check([rule(eq, agent_id=INBOUND)]) == []
    in_ = {"all": [{"field": "call.direction", "op": "in", "value": ["inbound"]}, FOUND]}
    assert check([rule(in_, agent_id=INBOUND)]) == []


def test_empty_ranges_warn_that_the_condition_never_matches() -> None:
    empty_time = {"field": "call.local_time", "op": "time_between", "value": ["09:00", "09:00"]}
    assert check([rule(empty_time)]) == [(["rules", 0, "conditions", "value"], "condition_never_matches", "warning")]
    inverted = {"all": [FOUND, {"field": "callee.attributes.age", "op": "between", "value": [60, 18]}]}
    assert check([rule(inverted)]) == [
        (["rules", 0, "conditions", "all", 1, "value"], "condition_never_matches", "warning")
    ]
    wraps = {"field": "call.local_time", "op": "time_between", "value": ["22:00", "06:00"]}
    same = {"field": "callee.attributes.age", "op": "between", "value": [18, 18]}
    assert check([rule({"all": [wraps, same]})]) == []
