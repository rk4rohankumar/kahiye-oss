from collections.abc import Iterable, Mapping
from datetime import datetime
from types import MappingProxyType
from typing import Any, Literal
from zoneinfo import ZoneInfo

from kahiye.contracts import RESERVED_KEYS, AgentConfig, CalleeContext, Direction, Locale

PRE_IDENTITY_ROOTS = frozenset({"agent", "tenant", "persona", "system"})
PRE_IDENTITY_CALLEE = frozenset({"callee.first_name", "callee.honorific"})
CALLEE_ROOTS = frozenset({"contact", "lookup", "vars", "memory", "trends", "campaign"})


def out_of_scope(paths: Iterable[str], scope: Literal["pre_identity", "callee"]) -> list[str]:
    roots = PRE_IDENTITY_ROOTS | (CALLEE_ROOTS if scope == "callee" else frozenset())
    return [path for path in paths if path.split(".")[0] not in roots and path not in PRE_IDENTITY_CALLEE]


def timezone_for(callee: CalleeContext, tenant_timezone: str) -> ZoneInfo:
    return ZoneInfo(callee.timezone or tenant_timezone)


def system_vars(now: datetime, tz: ZoneInfo, direction: Direction, locale: Locale) -> dict[str, str]:
    local = now.astimezone(tz)
    return {
        "now": local.strftime("%Y-%m-%d %H:%M"),
        "date": local.strftime("%Y-%m-%d"),
        "weekday": local.strftime("%A"),
        "call_direction": direction,
        "locale": locale,
    }


def vars_layer(
    agent: AgentConfig,
    callee: CalleeContext,
    request_variables: Mapping[str, str | int | float | bool],
    rule_variables: Mapping[str, str | int | float | bool] = MappingProxyType({}),
) -> dict[str, Any]:
    defaults = {v.key: v.default for v in agent.variables if v.default is not None}
    layers = (defaults, callee.variables, request_variables, rule_variables)
    return {key: value for layer in layers for key, value in layer.items() if key not in RESERVED_KEYS}


def build_namespace(
    base: Mapping[str, Any],
    *,
    callee: CalleeContext | None,
    vars_: Mapping[str, Any],
    visible_attributes: frozenset[str] | None = None,
) -> dict[str, Any]:
    reserved = {root: base[root] for root in PRE_IDENTITY_ROOTS | {"callee"} if root in base}
    if callee is None:
        return reserved
    return {
        "contact": {
            "name": callee.name or "",
            "external_id": callee.external_id or "",
            "language": callee.language or "",
            "attributes": {
                key: value
                for key, value in callee.attributes.items()
                if visible_attributes is None or key in visible_attributes
            },
        },
        "lookup": {"outcome": callee.lookup_outcome, "ambiguous": callee.ambiguous},
        "vars": dict(vars_),
        "memory": {},
        "trends": {},
        "campaign": {},
    } | reserved
