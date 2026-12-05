from datetime import date

from kahiye.callee.attributes import coerce_attributes
from kahiye.contracts.contacts import ContactAttributeDef


def attr(key: str, type_: str, **fields) -> ContactAttributeDef:
    return ContactAttributeDef.model_validate({"key": key, "type": type_, "label": key} | fields)


DEFS = {
    "vip": attr("vip", "boolean"),
    "visits": attr("visits", "number"),
    "plan": attr("plan", "enum", enum_values=["basic", "plus"]),
    "renewal": attr("renewal", "date"),
    "note": attr("note", "string"),
}


def test_boolean_strings_coerce_and_garbage_drops():
    for raw, expected in [("TRUE", True), ("no", False), ("Yes", True), ("0", False), ("1", True), (False, False)]:
        assert coerce_attributes({"vip": raw}, DEFS).declared == {"vip": expected}
    coerced = coerce_attributes(
        {
            "vip": "maybe",
            "visits": "twelve",
            "plan": "Plus",
            "renewal": "24/10/2026",
            "note": {"nested": 1},
        },
        DEFS,
    )
    assert coerced.declared == {}
    assert coerced.dropped == ["vip", "visits", "plan", "renewal", "note"]


def test_declared_types_coerce():
    coerced = coerce_attributes(
        {"visits": "4.5", "plan": "plus", "renewal": "2026-11-01", "note": 42, "vip": True},
        DEFS,
    )
    assert coerced.declared == {"visits": 4.5, "plan": "plus", "renewal": "2026-11-01", "note": "42", "vip": True}
    assert coerce_attributes({"visits": "7"}, DEFS).declared == {"visits": 7}
    assert coerce_attributes({"renewal": date(2026, 11, 1)}, DEFS).declared == {"renewal": "2026-11-01"}
    assert coerce_attributes({"renewal": "2026-02-30"}, DEFS).dropped == ["renewal"]
    assert coerce_attributes({"visits": True}, DEFS).dropped == ["visits"]
    assert coerce_attributes({"visits": "nan"}, DEFS).dropped == ["visits"]
    assert coerce_attributes({"note": "x" * 1001}, DEFS).dropped == ["note"]
    assert coerce_attributes({"note": "x" * 1000}, DEFS).declared == {"note": "x" * 1000}


def test_undeclared_scalars_are_kept_for_the_call_only():
    coerced = coerce_attributes({"tier": "gold", "score": 3, "ok": True, "tags": ["a"], "meta": {"a": 1}}, DEFS)
    assert coerced.declared == {}
    assert coerced.undeclared == {"tier": "gold", "score": 3, "ok": True}
    assert coerced.dropped == ["tags", "meta"]


def test_undeclared_strings_are_capped_like_declared_ones():
    coerced = coerce_attributes({"long": "x" * 1001, "fits": "x" * 1000}, DEFS)
    assert (coerced.undeclared, coerced.dropped) == ({"fits": "x" * 1000}, ["long"])


def test_numbers_are_ascii_finite_and_bounded():
    for raw in ("1_000", "１２", "١٢", "1e400", "inf", "-Infinity", 10**16, 1e16, float("inf"), " "):
        assert coerce_attributes({"visits": raw}, DEFS).dropped == ["visits"], raw
    for raw, expected in (("-3", -3), ("+2.5", 2.5), (" 12 ", 12), ("1e3", 1000.0), (10**15, 10**15)):
        assert coerce_attributes({"visits": raw}, DEFS).declared == {"visits": expected}, raw
    for raw in (float("nan"), float("inf")):
        assert coerce_attributes({"note": raw}, DEFS).dropped == ["note"]


def test_overlong_and_non_finite_values_drop():
    assert coerce_attributes({"visits": "9" * 5000}, DEFS).dropped == ["visits"]
    assert coerce_attributes({"visits": "1" + "0" * 40}, DEFS).dropped == ["visits"]
    coerced = coerce_attributes({"a": float("inf"), "b": float("nan"), "c": 1.5}, DEFS)
    assert (coerced.undeclared, coerced.dropped) == ({"c": 1.5}, ["a", "b"])
