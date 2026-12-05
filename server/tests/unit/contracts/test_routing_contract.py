import pytest
from fixtures import AGENT_ID, PERSONA_ID
from pydantic import ValidationError

from kahiye.contracts.routing import AllOf, Leaf, NotOf, RoutingRule, RuleSetPut, clean_loc

SPEC_RULE = {
    "id": None,
    "name": "Premium members inbound",
    "enabled": True,
    "conditions": {
        "all": [
            {"field": "call.direction", "op": "eq", "value": "inbound"},
            {"field": "callee.attributes.segment", "op": "eq", "value": "premium"},
            {"not": {"field": "lookup.outcome", "op": "in", "value": ["timeout", "error"]}},
        ]
    },
    "agent_id": AGENT_ID,
    "persona_id": PERSONA_ID,
    "variables": {"priority": "high"},
}


def rule(conditions: dict) -> dict:
    return SPEC_RULE | {"conditions": conditions}


def leaf(op: str = "eq", value: object = "x") -> dict:
    return {"field": "call.number", "op": op, "value": value}


def test_spec_example_rule_validates():
    parsed = RoutingRule.model_validate(SPEC_RULE)
    assert isinstance(parsed.conditions, AllOf)
    assert isinstance(parsed.conditions.all[2], NotOf)
    assert isinstance(parsed.conditions.all[0], Leaf)
    dumped = parsed.model_dump(mode="json")
    assert dumped == SPEC_RULE
    assert "not" in dumped["conditions"]["all"][2]
    assert RoutingRule.model_validate_json(parsed.model_dump_json()) == parsed


def test_depth_four_is_refused():
    RoutingRule.model_validate(rule({"all": [{"any": [leaf()]}]}))
    RoutingRule.model_validate(rule({"not": {"all": [leaf()]}}))
    for too_deep in (
        {"all": [{"any": [{"not": {"all": [leaf()]}}]}]},
        {"all": [{"any": [{"all": [leaf()]}]}]},
        {"not": {"not": {"not": leaf()}}},
    ):
        with pytest.raises(ValidationError, match="depth"):
            RoutingRule.model_validate(rule(too_deep))


def test_twenty_one_leaves_are_refused():
    RoutingRule.model_validate(rule({"all": [leaf()] * 20}))
    with pytest.raises(ValidationError, match="leaves"):
        RoutingRule.model_validate(rule({"all": [leaf()] * 10 + [{"any": [leaf()] * 11}]}))


def test_exists_takes_no_value_and_between_takes_two():
    RoutingRule.model_validate(rule(leaf("exists", None)))
    RoutingRule.model_validate(rule(leaf("between", [1, 5])))
    RoutingRule.model_validate(rule(leaf("weekday_in", ["mon"])))
    RoutingRule.model_validate(rule(leaf("gt", 3)))
    for bad in (
        leaf("exists", "x"),
        leaf("missing", 0),
        leaf("between", [1]),
        leaf("time_between", ["09:00", "12:00", "18:00"]),
        leaf("in", []),
        leaf("not_in", ["a"] * 51),
        leaf("weekday_in", "mon"),
        leaf("eq", None),
        leaf("gt", [1, 2]),
        leaf("contains", {"a": 1}),
    ):
        with pytest.raises(ValidationError, match="value"):
            RoutingRule.model_validate(rule(bad))


def test_hundred_and_one_rules_are_refused():
    RuleSetPut.model_validate({"rules": [SPEC_RULE] * 100, "default_agent_id": AGENT_ID})
    with pytest.raises(ValidationError, match="at most 100 items"):
        RuleSetPut.model_validate({"rules": [SPEC_RULE] * 101, "default_agent_id": AGENT_ID})


def test_rule_limits_on_name_variables_and_field():
    with pytest.raises(ValidationError, match="at least 1 character"):
        RoutingRule.model_validate(SPEC_RULE | {"name": ""})
    with pytest.raises(ValidationError, match="at most 80 characters"):
        RoutingRule.model_validate(SPEC_RULE | {"name": "n" * 81})
    with pytest.raises(ValidationError, match="at most 20 items"):
        RoutingRule.model_validate(SPEC_RULE | {"variables": {f"v{i}": i for i in range(21)}})
    with pytest.raises(ValidationError, match="at most 128 characters"):
        RoutingRule.model_validate(rule({"field": "f" * 129, "op": "exists"}))
    with pytest.raises(ValidationError, match="at least 1 item"):
        RoutingRule.model_validate(rule({"all": []}))


def test_one_error_per_bad_leaf_with_clean_locs():
    with pytest.raises(ValidationError) as err:
        RoutingRule.model_validate(
            rule({"all": [{"field": "f" * 129, "op": "eq", "value": "x"}, {"not": {"any": [leaf("bogus")]}}, "oops"]})
        )
    locs = [clean_loc(e["loc"]) for e in err.value.errors()]
    assert locs == [
        ("conditions", "all", 0, "field"),
        ("conditions", "all", 1, "not", "any", 0, "op"),
        ("conditions", "all", 2),
    ]


def test_value_shape_error_carries_the_leaf_path():
    with pytest.raises(ValidationError) as err:
        RoutingRule.model_validate(rule({"all": [leaf(), {"not": {"all": [leaf("in", [])]}}]}))
    [error] = err.value.errors()
    assert clean_loc(error["loc"]) == ("conditions", "all", 1, "not", "all", 0, "value")
    assert "in takes a list of 1-50 scalar values" in error["msg"]
