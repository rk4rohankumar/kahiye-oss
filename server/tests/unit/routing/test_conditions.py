from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kahiye.contracts.routing import AllOf, AnyOf, Condition, Leaf, NotOf, Operator
from kahiye.routing.conditions import evaluate

SEG = "callee.attributes.segment"
AGE = "callee.attributes.age"
FOUND = "callee.found"
TIER = "callee.attributes.tier"
DUE = "callee.attributes.due_on"
TIME = "call.local_time"
DAY = "call.weekday"

FACTS: dict[str, Any] = {
    SEG: "premium",
    AGE: 72,
    FOUND: True,
    TIER: "gold",
    DUE: "2026-10-25",
    TIME: "09:30",
    DAY: "tue",
}

# (field, op, value, expected) — one row per operator x type
ROWS: list[tuple[str, Operator, Any, bool]] = [
    # string
    (SEG, "eq", "premium", True),
    (SEG, "eq", "basic", False),
    (SEG, "neq", "basic", True),
    (SEG, "neq", "premium", False),
    (SEG, "in", ["basic", "premium"], True),
    (SEG, "in", ["basic"], False),
    (SEG, "not_in", ["basic"], True),
    (SEG, "not_in", ["premium"], False),
    (SEG, "exists", None, True),
    (SEG, "missing", None, False),
    (SEG, "contains", "emi", True),
    (SEG, "contains", "xyz", False),
    (SEG, "starts_with", "pre", True),
    (SEG, "starts_with", "mium", False),
    # number
    (AGE, "eq", 72, True),
    (AGE, "eq", 72.0, True),
    (AGE, "neq", 70, True),
    (AGE, "in", [70, 72], True),
    (AGE, "not_in", [70, 72], False),
    (AGE, "gt", 70, True),
    (AGE, "gt", 72, False),
    (AGE, "gte", 72, True),
    (AGE, "lt", 72, False),
    (AGE, "lte", 72, True),
    (AGE, "between", [60, 80], True),
    (AGE, "between", [73, 80], False),
    (AGE, "exists", None, True),
    (AGE, "missing", None, False),
    # boolean
    (FOUND, "eq", True, True),
    (FOUND, "eq", False, False),
    (FOUND, "neq", False, True),
    (FOUND, "exists", None, True),
    (FOUND, "missing", None, False),
    # enum
    (TIER, "eq", "gold", True),
    (TIER, "neq", "gold", False),
    (TIER, "in", ["gold", "silver"], True),
    (TIER, "not_in", ["gold"], False),
    (TIER, "exists", None, True),
    (TIER, "missing", None, False),
    # date
    (DUE, "eq", "2026-10-25", True),
    (DUE, "neq", "2026-10-25", False),
    (DUE, "gt", "2026-10-24", True),
    (DUE, "gte", "2026-10-26", False),
    (DUE, "lt", "2026-11-01", True),
    (DUE, "lte", "2026-10-24", False),
    (DUE, "between", ["2026-10-01", "2026-10-31"], True),
    (DUE, "between", ["2026-11-01", "2026-11-30"], False),
    (DUE, "exists", None, True),
    (DUE, "missing", None, False),
    # time
    (TIME, "time_between", ["09:00", "17:00"], True),
    (TIME, "time_between", ["10:00", "17:00"], False),
    (TIME, "exists", None, True),
    (TIME, "missing", None, False),
    # weekday
    (DAY, "weekday_in", ["mon", "tue"], True),
    (DAY, "weekday_in", ["sat", "sun"], False),
]


@pytest.mark.parametrize(("field", "op", "value", "expected"), ROWS)
def test_operator_by_type(field: str, op: Operator, value: Any, expected: bool) -> None:
    result = evaluate(Leaf(field=field, op=op, value=value), FACTS)
    assert result.matched is expected
    assert (result.first_failed_leaf is None) is expected


def test_missing_field_is_false_except_missing() -> None:
    assert evaluate(Leaf(field=SEG, op="eq", value="premium"), {}).matched is False
    assert evaluate(Leaf(field=SEG, op="neq", value="premium"), {}).matched is False
    assert evaluate(Leaf(field=SEG, op="missing"), {}).matched is True
    assert evaluate(Leaf(field=SEG, op="exists"), {}).matched is False


def test_type_mismatch_is_false_not_an_error() -> None:
    assert evaluate(Leaf(field=SEG, op="gt", value=5), {SEG: "abc"}).matched is False
    assert evaluate(Leaf(field=SEG, op="gt", value="abc"), {SEG: "abd"}).matched is False
    assert evaluate(Leaf(field=AGE, op="contains", value="7"), {AGE: 72}).matched is False
    assert evaluate(Leaf(field=FOUND, op="eq", value=1), {FOUND: True}).matched is False


def test_time_between_wraps_midnight() -> None:
    night = Leaf(field=TIME, op="time_between", value=["22:00", "06:00"])
    assert evaluate(night, {TIME: "23:30"}).matched is True
    assert evaluate(night, {TIME: "05:59"}).matched is True
    assert evaluate(night, {TIME: "12:00"}).matched is False


def test_first_failed_leaf_names_the_leaf_in_all() -> None:
    cond = AllOf(all=[Leaf(field=FOUND, op="eq", value=True), Leaf(field=SEG, op="eq", value="premium")])
    result = evaluate(cond, {FOUND: True, SEG: "basic"})
    assert result.matched is False
    assert result.first_failed_leaf == 'callee.attributes.segment eq "premium"'


def test_first_failed_leaf_prefixes_not() -> None:
    cond = NotOf.model_validate({"not": Leaf(field=SEG, op="eq", value="premium")})
    result = evaluate(cond, FACTS)
    assert result.matched is False
    assert result.first_failed_leaf == 'not callee.attributes.segment eq "premium"'


def test_any_matches_when_one_child_matches() -> None:
    cond = AnyOf(any=[Leaf(field=SEG, op="eq", value="basic"), Leaf(field=AGE, op="gt", value=70)])
    assert evaluate(cond, FACTS).matched is True


FIELDS = st.sampled_from([SEG, AGE, FOUND, TIER, DUE, TIME, DAY, "nope"])
OPS = st.sampled_from(
    [
        "eq",
        "neq",
        "in",
        "not_in",
        "exists",
        "missing",
        "gt",
        "gte",
        "lt",
        "lte",
        "between",
        "contains",
        "starts_with",
        "time_between",
        "weekday_in",
    ]
)
SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.floats(),
    st.text(max_size=8),
    st.sampled_from(["22:00", "06:00", "2026-10-25", "mon", "premium", "25:99"]),
)
VALUES = st.one_of(SCALARS, st.lists(SCALARS, max_size=4), st.dictionaries(st.text(max_size=3), SCALARS, max_size=2))


def conditions() -> st.SearchStrategy[Condition]:
    leaf = st.builds(Leaf.model_construct, field=FIELDS, op=OPS, value=VALUES)  # unchecked shapes too
    return st.recursive(
        leaf,
        lambda inner: st.one_of(
            st.builds(AllOf, all=st.lists(inner, min_size=1, max_size=3)),
            st.builds(AnyOf, any=st.lists(inner, min_size=1, max_size=3)),
            st.builds(lambda c: NotOf.model_validate({"not": c}), inner),
        ),
        max_leaves=8,
    )


def facts() -> st.SearchStrategy[dict[str, Any]]:
    return st.dictionaries(FIELDS, VALUES, max_size=6)


@settings(max_examples=300)
@given(cond=conditions(), facts=facts())
def test_evaluate_never_raises(cond: Condition, facts: dict[str, Any]) -> None:
    r = evaluate(cond, facts)
    assert isinstance(r.matched, bool)
    assert (r.first_failed_leaf is None) is r.matched
