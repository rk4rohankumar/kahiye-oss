from collections.abc import Mapping, Sequence
from typing import get_args

from kahiye.contracts.callsetup import LookupOutcome
from kahiye.contracts.contacts import ContactAttributeDef
from kahiye.contracts.routing import FieldType, Operator, RoutingField

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
ATTRIBUTE_PREFIX = "callee.attributes."

OPS_BY_TYPE: Mapping[FieldType, tuple[Operator, ...]] = {
    "string": ("eq", "neq", "in", "not_in", "exists", "missing", "contains", "starts_with"),
    "number": ("eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte", "between", "exists", "missing"),
    "boolean": ("eq", "neq", "exists", "missing"),
    "enum": ("eq", "neq", "in", "not_in", "exists", "missing"),
    "date": ("eq", "neq", "gt", "gte", "lt", "lte", "between", "exists", "missing"),
    "time": ("time_between", "exists", "missing"),
    "weekday": ("weekday_in",),
}


def _field(name: str, type_: FieldType, label: str, enum_values: Sequence[str] | None = None) -> RoutingField:
    values = list(enum_values) if enum_values is not None else None
    return RoutingField(field=name, type=type_, ops=list(OPS_BY_TYPE[type_]), enum_values=values, label=label)


BASE_FIELDS: tuple[RoutingField, ...] = (
    _field("callee.found", "boolean", "Callee found"),
    _field("callee.source", "enum", "Callee source", ["upload", "lookup", "both", "none"]),
    _field("callee.language", "string", "Callee language"),
    _field("lookup.outcome", "enum", "Lookup outcome", get_args(LookupOutcome)),
    _field("lookup.ambiguous", "boolean", "Lookup ambiguous"),
    _field("call.direction", "enum", "Call direction", ["inbound", "outbound"]),
    _field("call.number", "string", "Our number"),
    _field("call.campaign", "string", "Campaign"),
    _field("call.local_hour", "number", "Local hour"),
    _field("call.local_time", "time", "Local time"),
    _field("call.weekday", "weekday", "Weekday", WEEKDAYS),
    _field("contact.calls_count", "number", "Calls so far"),
    _field("contact.days_since_last_call", "number", "Days since last call"),
    _field("contact.last_outcome", "string", "Last outcome (from sub-project 6)"),
)


def field_catalogue(attrs: Sequence[ContactAttributeDef]) -> list[RoutingField]:
    declared = [_field(ATTRIBUTE_PREFIX + a.key, a.type, a.label, a.enum_values) for a in attrs]
    return [*BASE_FIELDS, *declared]
