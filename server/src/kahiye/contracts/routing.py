import math
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Discriminator, Field, Tag, ValidationInfo, field_validator, model_validator

from kahiye.contracts.calls import VariableKey, VariableValue
from kahiye.contracts.common import Contract, omit_none

Operator = Literal[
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
FieldType = Literal["string", "number", "boolean", "enum", "date", "time", "weekday"]
MAX_DEPTH = 3
MAX_LEAVES = 20
NO_VALUE_OPS = frozenset({"exists", "missing"})
LIST_OPS = frozenset({"in", "not_in", "weekday_in"})
PAIR_OPS = frozenset({"between", "time_between"})


def is_scalar(value: object) -> bool:
    return isinstance(value, str | int) or (isinstance(value, float) and math.isfinite(value))


def scalars(value: object, low: int, high: int) -> bool:
    return isinstance(value, list) and low <= len(value) <= high and all(is_scalar(v) for v in value)


def value_problem(op: str, value: object) -> str | None:
    if op in NO_VALUE_OPS:
        return None if value is None else f"{op} takes no value"
    if op in LIST_OPS:
        return None if scalars(value, 1, 50) else f"{op} takes a list of 1-50 scalar values"
    if op in PAIR_OPS:
        return None if scalars(value, 2, 2) else f"{op} takes a list of two scalar values"
    return None if is_scalar(value) else f"{op} takes a single scalar value"


class Leaf(Contract):
    field: str = Field(max_length=128)
    op: Operator
    value: Any = Field(default=None, exclude_if=omit_none, validate_default=True)

    @field_validator("value")
    @classmethod
    def _shape(cls, value: object, info: ValidationInfo) -> object:
        if (op := info.data.get("op")) is not None and (problem := value_problem(op, value)):
            raise ValueError(problem)
        return value


class AllOf(Contract):
    all: list["Condition"] = Field(min_length=1)


class AnyOf(Contract):
    any: list["Condition"] = Field(min_length=1)


class NotOf(Contract):
    not_: "Condition" = Field(alias="not")


GROUP_KEYS = ("all", "any", "not")
TAGS = frozenset({*GROUP_KEYS, "leaf"})


def condition_kind(value: object) -> str | None:
    match value:
        case AllOf():
            return "all"
        case AnyOf():
            return "any"
        case NotOf():
            return "not"
        case Leaf():
            return "leaf"
        case dict():
            return next((key for key in GROUP_KEYS if key in value), "leaf")
        case _:
            return None


Condition = Annotated[
    Annotated[AllOf, Tag("all")]
    | Annotated[AnyOf, Tag("any")]
    | Annotated[NotOf, Tag("not")]
    | Annotated[Leaf, Tag("leaf")],
    Discriminator(
        condition_kind,
        custom_error_type="condition_type",
        custom_error_message="a condition is an object with all, any, not or field",
    ),
]
for _model in (AllOf, AnyOf, NotOf):
    _model.model_rebuild()


def clean_loc(loc: tuple[str | int, ...] | list[str | int]) -> tuple[str | int, ...]:
    """Drops the union tags in condition locs: conditions.all.all.0.leaf.value -> conditions.all.0.value."""
    out: list[str | int] = []
    at_condition = False
    for part in loc:
        if at_condition and part in TAGS:
            at_condition = False
            continue
        out.append(part)
        prev = out[-2] if len(out) > 1 else None
        at_condition = part in ("conditions", "not") or (isinstance(part, int) and prev in ("all", "any"))
    return tuple(out)


def children(cond: Condition) -> list[Condition]:
    match cond:
        case AllOf():
            return cond.all
        case AnyOf():
            return cond.any
        case NotOf():
            return [cond.not_]
        case Leaf():
            return []


def depth(cond: Condition) -> int:
    return 1 + max((depth(child) for child in children(cond)), default=0)


def leaves(cond: Condition) -> list[Leaf]:
    if isinstance(cond, Leaf):
        return [cond]
    return [leaf for child in children(cond) for leaf in leaves(child)]


class RoutingRule(Contract):
    id: UUID | None = None
    name: str = Field(min_length=1, max_length=80)
    enabled: bool = True
    conditions: Condition
    agent_id: UUID
    persona_id: UUID | None = None
    variables: dict[VariableKey, VariableValue] = Field(default={}, max_length=20)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (found := depth(self.conditions)) > MAX_DEPTH:
            raise ValueError(f"conditions depth {found} exceeds {MAX_DEPTH}")
        found_leaves = leaves(self.conditions)
        if len(found_leaves) > MAX_LEAVES:
            raise ValueError(f"conditions have {len(found_leaves)} leaves, at most {MAX_LEAVES}")
        return self


class RuleSetPut(Contract):
    rules: list[RoutingRule] = Field(max_length=100)
    default_agent_id: UUID


class RuleIssue(Contract):
    loc: list[str | int]
    code: str
    message: str
    severity: Literal["error", "warning"]


class RuleSetView(Contract):
    ruleset_version: int
    rules: list[RoutingRule]
    default_agent_id: UUID
    warnings: list[RuleIssue]


class RuleSetRevision(Contract):
    ruleset_version: int
    replaced_at: AwareDatetime
    actor_kind: str
    actor_label: str | None
    rules: list[RoutingRule]
    default_agent_id: UUID


class RoutingField(Contract):
    field: str
    type: FieldType
    ops: list[Operator]
    enum_values: list[str] | None = None
    label: str
