import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from kahiye.contracts.contacts import ContactAttributeDef

MAX_STRING = 1000
MAX_NUMBER = 10**15
MAX_NUMBER_TEXT = 32
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)
INTEGER_RE = re.compile(r"[+-]?\d+", re.ASCII)
NUMBER_RE = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", re.ASCII)
BOOLEANS = {"true": True, "yes": True, "1": True, "false": False, "no": False, "0": False}


class _Drop(Exception):
    pass


@dataclass
class Coerced:
    declared: dict[str, Any] = field(default_factory=dict)
    undeclared: dict[str, Any] = field(default_factory=dict)
    dropped: list[str] = field(default_factory=list)


def _bounded(number: int | float) -> int | float:
    if (isinstance(number, float) and not math.isfinite(number)) or abs(number) > MAX_NUMBER:
        raise _Drop
    return number


def _number(value: Any) -> int | float:
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        raise _Drop
    if not isinstance(value, str):
        return _bounded(value)
    text = value.strip()
    if len(text) > MAX_NUMBER_TEXT or not NUMBER_RE.fullmatch(text):
        raise _Drop
    try:
        return _bounded(int(text) if INTEGER_RE.fullmatch(text) else float(text))
    except (ValueError, OverflowError):
        raise _Drop from None


def _boolean(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in BOOLEANS:
        return BOOLEANS[value.strip().lower()]
    raise _Drop


def _date(value: Any) -> str:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str) and DATE_RE.match(value):
        try:
            date.fromisoformat(value)
        except ValueError:
            raise _Drop from None
        return value
    raise _Drop


def _string(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        raise _Drop
    if isinstance(value, float) and not math.isfinite(value):
        raise _Drop
    text = str(value)
    if len(text) > MAX_STRING:
        raise _Drop
    return text


def _coerce(value: Any, definition: ContactAttributeDef) -> Any:
    match definition.type:
        case "number":
            return _number(value)
        case "boolean":
            return _boolean(value)
        case "enum":
            if isinstance(value, str) and value in (definition.enum_values or ()):
                return value
            raise _Drop
        case "date":
            return _date(value)
        case "string":
            return _string(value)


def coerce_attributes(raw: Mapping[str, Any], defs: Mapping[str, ContactAttributeDef]) -> Coerced:
    coerced = Coerced()
    for key, value in raw.items():
        if value is None:
            continue
        definition = defs.get(key)
        if definition is None:
            if isinstance(value, str) and len(value) > MAX_STRING:
                coerced.dropped.append(key)
            elif isinstance(value, str | int | bool) or (isinstance(value, float) and math.isfinite(value)):
                coerced.undeclared[key] = value
            else:
                coerced.dropped.append(key)
            continue
        try:
            coerced.declared[key] = _coerce(value, definition)
        except _Drop:
            coerced.dropped.append(key)
    return coerced
