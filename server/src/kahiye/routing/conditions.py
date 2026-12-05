import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from kahiye.contracts.routing import AllOf, AnyOf, Condition, Leaf, NotOf

Facts = Mapping[str, Any]

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


@dataclass
class Evaluation:
    matched: bool
    first_failed_leaf: str | None


def render(leaf: Leaf) -> str:
    if leaf.op in ("exists", "missing"):
        return f"{leaf.field} {leaf.op}"
    return f"{leaf.field} {leaf.op} {json.dumps(leaf.value, ensure_ascii=False, default=str)}"


def evaluate(cond: Condition, facts: Facts) -> Evaluation:
    match cond:
        case AllOf():
            for child in cond.all:
                result = evaluate(child, facts)
                if not result.matched:
                    return result
            return Evaluation(True, None)
        case AnyOf():
            first: Evaluation | None = None
            for child in cond.any:
                result = evaluate(child, facts)
                if result.matched:
                    return result
                first = first or result
            return first or Evaluation(False, "any")
        case NotOf():
            if evaluate(cond.not_, facts).matched:
                return Evaluation(False, f"not {_first_leaf(cond.not_)}")
            return Evaluation(True, None)
        case Leaf():
            return Evaluation(True, None) if _leaf(cond, facts) else Evaluation(False, render(cond))


def _first_leaf(cond: Condition) -> str:
    match cond:
        case Leaf():
            return render(cond)
        case AllOf():
            return _first_leaf(cond.all[0])
        case AnyOf():
            return _first_leaf(cond.any[0])
        case NotOf():
            return f"not {_first_leaf(cond.not_)}"


def _is_number(v: object) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _is_date(v: object) -> bool:
    return isinstance(v, str) and DATE_RE.match(v) is not None


def _kind(a: object, b: object) -> bool:
    if _is_number(a) and _is_number(b):
        return True
    return type(a) is type(b) and isinstance(a, str | bool)


def _same(a: object, b: object) -> bool:
    return _kind(a, b) and a == b


def _ordered(a: object, b: object) -> bool:
    return (_is_number(a) and _is_number(b)) or (_is_date(a) and _is_date(b))


def _cmp(a: Any, op: str, b: Any) -> bool:
    if not _ordered(a, b):
        return False
    match op:
        case "gt":
            return a > b
        case "gte":
            return a >= b
        case "lt":
            return a < b
        case _:
            return a <= b


def _pair(value: object) -> tuple[Any, Any] | None:
    if isinstance(value, list) and len(value) == 2:
        return value[0], value[1]
    return None


def _leaf(leaf: Leaf, facts: Facts) -> bool:
    fact = facts.get(leaf.field)
    if leaf.op == "missing":
        return fact is None
    if fact is None:
        return False
    value = leaf.value
    match leaf.op:
        case "exists":
            return True
        case "eq":
            return _same(fact, value)
        case "neq":
            return _kind(fact, value) and fact != value
        case "in" | "weekday_in":
            return isinstance(value, list) and any(_same(fact, v) for v in value)
        case "not_in":
            return isinstance(value, list) and all(_kind(fact, v) and fact != v for v in value)
        case "gt" | "gte" | "lt" | "lte":
            return _cmp(fact, leaf.op, value)
        case "between":
            pair = _pair(value)
            return pair is not None and _cmp(fact, "gte", pair[0]) and _cmp(fact, "lte", pair[1])
        case "contains":
            return isinstance(fact, str) and isinstance(value, str) and value in fact
        case "starts_with":
            return isinstance(fact, str) and isinstance(value, str) and fact.startswith(value)
        case "time_between":
            pair = _pair(value)
            if pair is None or not all(isinstance(t, str) and TIME_RE.match(t) for t in (fact, *pair)):
                return False
            start, end = pair
            return start <= fact < end if start <= end else fact >= start or fact < end
        case _:
            return False
